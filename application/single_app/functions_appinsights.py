# functions_appinsights.py

import copy
import hashlib
import logging
import os
import re
import sys
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime
from typing import Any, Dict, Optional, Tuple

from azure.monitor.opentelemetry import configure_azure_monitor
import app_settings_cache
from functions_assist_diagnostics import ASSIST_DIAGNOSTIC_TEXT, safe_assist_diagnostics
from semantic_kernel_plugins.sql_connection_diagnostics import (
    SQL_CONTEXT_KEYS, SQL_ENGINES, valid_native_error, valid_sql_context_property, valid_sqlstate,
)

# Names other modules take from this one, through `from functions_appinsights import *` or by name.
# functional_tests/test_module_all_exports.py fails when a module uses a name from
# here that is missing, or when a name here has no user. Modules import what this
# module imports (logging, os, log_event, config names) themselves.
__all__ = [
    "configure_diagnostic_context_provider",
    "ensure_console_error_logging",
    "setup_appinsights_logging",
]


# Singleton for the logger and Azure Monitor configuration
_appinsights_logger = None
_azure_monitor_configured = False
_logging_settings_load_state = threading.local()
_diagnostic_context = ContextVar("simplechat_diagnostic_context", default=None)
_diagnostic_context_provider = None
CONSOLE_ERROR_HANDLER_ATTRIBUTE = "_simplechat_console_error_handler"
CONSOLE_ERROR_LOG_FORMAT = "[%(asctime)s] %(levelname)s in %(name)s: %(message)s"
REDACTED_LOG_VALUE = "***REDACTED***"
MAX_LOG_STRING_LENGTH = 8192
SENSITIVE_LOG_KEY_FRAGMENTS = (
    "accesstoken",
    "accountkey",
    "apikey",
    "authkey",
    "authorization",
    "clientsecret",
    "connectionstring",
    "cookie",
    "credential",
    "encryptionkey",
    "keypair",
    "masterkey",
    "password",
    "primarykey",
    "privatekey",
    "sas",
    "secondarykey",
    "secret",
    "sessionkey",
    "sharedaccesssignature",
    "signingkey",
    "storagekey",
    "subscriptionkey",
    "token",
)
# Names that carry a credential only when they are the whole key. Matching these as
# substrings would redact benign configuration such as key_encoding or partition_key_path,
# so they are compared against the fully normalized key instead.
SENSITIVE_LOG_KEY_EXACT = (
    "key",
    "keys",
    "pass",
    "passphrase",
    "pwd",
    "sig",
    "signature",
)
EXTERNAL_EVENT_SENSITIVE_KEY_FRAGMENTS = (
    "email",
    "userid",
    "groupid",
    "publicworkspaceid",
    "scopevalue",
    "sourceid",
)
SECRET_ASSIGNMENT_RE = re.compile(
    r"(?i)\b(api[-_]?key|access[-_]?token|client[-_]?secret|connection[-_]?string|password|secret|subscription[-_]?key|token|sig|signature)=([^&\s,;]+)"
)
AUTHORIZATION_VALUE_RE = re.compile(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+")
LOG_CONTROL_CHAR_RE = re.compile(r"[\r\n\t]+")
# Identifier privacy (from 1.0.205). Every identifier this application issues or receives is a
# GUID or contains one: Entra object ids and conversation, message, agent, document, group,
# workflow and run ids. In text that leaves for Application Insights, an identifier-shaped run
# shows as ``id:<first 12 hex of its SHA-256>``, a prefix of the ``sc_<key>_hash`` an ``extra``
# id key gets, so a record can still be found from an id; an email address leaves as ``[email]``.
#
# One rule covers a GUID however it is written (with dashes, without, or cut short): a run of
# hex digits and dashes, not part of a longer word, holding at least
# ``IDENTIFIER_MIN_HEX_DIGITS`` hex digits with both a digit and a letter among them. Plain
# numbers (counts, timestamps) and plain words have no letter or no digit and stay as written.
IDENTIFIER_HEX_RUN_RE = re.compile(r"[0-9A-Fa-f-]+")
IDENTIFIER_MIN_HEX_DIGITS = 8
# An email is found from its "@": the domain run is one character class, the local part is
# read backwards by hand, and the runs of separate addresses never overlap, so scanning stays
# linear on any input (a pattern that starts with the local part is quadratic on long runs).
IDENTIFIER_EMAIL_DOMAIN_RE = re.compile(r"@[A-Za-z0-9.-]+")
IDENTIFIER_EMAIL_LOCAL_CHARACTERS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._%+-"
)
IDENTIFIER_TOKEN_PREFIX = "id:"
IDENTIFIER_TOKEN_LENGTH = 12
REDACTED_EMAIL_VALUE = "[email]"
# An ``extra`` key naming one identifier (``user_id``, ``agent_id``, ``run_id``...) also leaves
# as ``sc_<key>_hash``. Values longer than this are not identifiers and are not hashed.
IDENTIFIER_HASH_MAX_LENGTH = 128
IDENTIFIER_KEY_RE = re.compile(r"(?i)[a-z][a-z0-9_]{0,76}_id")
# Kept-text keys holding a reference a service or this application issued (a correlation id a
# support ticket quotes as issued, an endpoint fingerprint), not a person's or a record's; their
# ids are not replaced. Emails still are.
SERVICE_CORRELATION_TEXT_KEYS = frozenset({
    "correlationid", "diagnosticrunid", "endpointfingerprint", "httpattemptid", "jobid",
    "providerrequestid",
})
LOG_RECORD_RESERVED_ATTRS = {
    "args",
    "asctime",
    "created",
    "exc_info",
    "exc_text",
    "filename",
    "funcName",
    "levelname",
    "levelno",
    "lineno",
    "message",
    "module",
    "msecs",
    "msg",
    "name",
    "pathname",
    "process",
    "processName",
    "relativeCreated",
    "stack_info",
    "thread",
    "threadName",
}
LOGGER_EVENT_MESSAGE = "[SIMPLE_CHAT_LOG_EVENT]"
LOGGER_DEBUG_MESSAGE = "[SIMPLE_CHAT_DEBUG_TRACE]"
LOGGER_FALLBACK_MESSAGE = "[SIMPLE_CHAT_LOG_FALLBACK]"
LOGGER_EXTERNAL_EVENT_MESSAGE = "[SIMPLE_CHAT_EXTERNAL_EVENT]"
MAX_EXTERNAL_EVENT_STRING_LENGTH = 256
LOGGER_SAFE_TEXT_MAX_LENGTH = 1024
LOGGER_APPLICATION_VERSION_MAX_LENGTH = 64
EXCEPTION_TYPE_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
EXCEPTION_SITE_MAX_FRAMES = 6
# ``error_site``: frames as ``file.py:function:line``, innermost first. ``format_error_site``
# writes it and ``error_site_frames`` reads it.
ERROR_SITE_SEPARATOR = " < "
ERROR_SITE_FRAME_RE = re.compile(r"([^:\s]+\.py):([^:\s]+):([0-9]+)")
_APPLICATION_ROOT = os.path.dirname(os.path.abspath(__file__))
# Diagnostic keys whose sanitized text may be retained; everything else stays a length.
LOGGER_SAFE_TEXT_KEYS = frozenset({
    "attempt",
    "container",
    "containername",
    "correlationid",
    "diagnosticrunid",
    "endpointfingerprint",
    "error",
    "errorsite",
    "errortype",
    "failurereasons",
    "failuresummary",
    "indexname",
    "httpattemptid",
    "jobid",
    "operation",
    "providerrequestid",
    "reason",
    "resource",
    "resourcename",
    "responsetype",
    "service",
    "stage",
    "status",
    "step",
    "taskname",
})
LOGGER_WORKFLOW_HASH_KEYS = frozenset({
    "useridhash", "conversationidhash", "turnidhash", "runidhash", "stepidhash", "producerstepidhash",
    "documentidhash", "plannerbindinghash", "documentsethash",
    "consumerrunidhash",
    "nativecursorhash", "nextnativecursorhash",
    "resultaliashash",
    # The file a waiting run waits on (from 1.0.19).
    "outputidhash",
})
# Application-owned snake_case codes; any other text under these keys is dropped.
LOGGER_WORKFLOW_CODE_KEYS = frozenset({
    "validationcode", "validationrule", "responsefailure", "responsefinishreason",
    "executioncode", "outputcode", "durablestatus",
    "failurecode", "authorityreason", "capabilityid", "outputformat", "producercapabilityid",
    "executionpath", "outcome",
    "schemakeyword", "argumentfield", "resultkind", "sourceformat",
    # Where a rejected or failed native calculation went wrong; closed code tokens only.
    "argumentkeyword", "argumentpath", "argumentbranch", "expectedtype",
    "nativecheck", "nativerole", "nativecategory", "nativestepop", "nativetransformcode",
    "nativeleftcategory", "nativerightcategory",
    # Planning shape diagnostics and the progress ledger: registry and server codes only.
    "bindingproblem", "misplacedargument", "recovery", "progressoutcome",
    # Whether a run's binding was saved or found changed, what a calculation's author was
    # told, and a step's status when its outputs did not match the plan.
    "bindingoutcome", "correctioncategory", "correctionorigin", "taskstatus",
    # The named check behind a returned calculation, and why a document analysis is partial.
    "correctioncheck", "validationstatus", "executionstatus", "presentationstatus", "coveragestatus",
    # The check that stopped an action or a model call, a refused selection's code, the cause a
    # calculation ended on, and where a model's input limit came from.
    "failurerule", "executionrule", "errorcode", "calculationcause", "limitsource", "limitstatus",
    # Server codes added with 0.261.514 whose values were dropped here (found in the next test
    # run): whether a refused reply was a content filter or the model's own refusal and which
    # filter categories, whether a calculation's author kept or revised its result, what was
    # done with an attempt the server could not start, which checkpoint stage refused a run,
    # and whose message a plan's saved conversation no longer matched.
    "refusalkind", "filteredcategories", "reviewoutcome", "releaseoutcome", "checkpointstage",
    "messagerole",
    # How a request that did not fit was sized and refused: whether its response length was
    # requested or automatic, the budget's decision, and the estimator behind the counts.
    "outputreservation", "budgetdecision", "sizeestimator",
    # Where the estimator's encoding came from (catalog, library or none), and the schema
    # keyword a calculation program failed.
    "sizeestimatorsource", "nativeschemakeyword",
    # The saved state of the file a failed file step was producing.
    "outputstate",
    # What a cell held, by the calculation's own reading, where a number was expected.
    "nativevaluekind",
    # What the first and the previous corrected planning attempts were refused for.
    "firstvalidationrule", "previousvalidationrule",
    # The kind of run an agent's question to the user belongs to (chat or orchestration).
    "continuationmode", "continuedby",
    # Added in 1.0.19: which path recorded an offer of a run's next attempt and why the recovery
    # it offers is or is not available (the recovery's own reason code), what a waiting run
    # waits on, and who holds the claim of that file's attempt.
    "offerpath", "recoveryreason", "waitkind", "claimholder",
    # What a question's specification was instead of a JSON object, and the first rule its
    # requested schema departed from.
    "specificationkind", "firstschemaproblemrule",
    # The turn ledger: how a turn and its last attempt ended, and where an entry that lost a
    # fact was recorded. Closed vocabulary and server codes only.
    "turnoutcome", "lastattemptoutcome", "lastattemptcode",
    "ledgerphase", "ledgerauthor", "ledgerkind",
    # Server codes whose values were dropped here (found in the sixth test run, 0.261.540):
    # how an answer check ended and which format rule the answer broke, and the array of
    # a calculation program that broke its schema.
    "checkstatus", "reasoncode", "checkkind", "deterministicstatus", "candidatevalidationcode",
    "nativeschemapath",
    # Which ownership check a file attempt lost, what the scheduler was doing when an item
    # could not be confirmed, and which rule refused an action (0.261.546).
    "ownershipreason", "scope",
    # The code and rule of a finding that was returned with nothing to act on (0.261.549).
    "findingcode", "findingrule",
    # How one run of a calculation program ended, and which function an action step called,
    # of which kind of action, with what outcome and error type (0.261.553). Code-owned
    # names only: the caller drops any other text before it reaches here.
    "evaluationoutcome", "functionname", "plugintype", "functionoutcome", "actionerrortype",
    "revisionoutcome",
    # Found missing in the eleventh test run (0.261.555) and added in 1.0.2: what a
    # calculation's author said was missing and which check answered it, the rule a file's
    # content was refused for, the web search provider's own code and how the search ended,
    # what changed in a conversation under a run, and what stood where a plan step belongs.
    "statementkind", "statementcheck", "renderrule", "providercode", "searchstatus",
    "contextchange", "stepvaluekind",
    # Added in 1.0.8: who corrected an answer whose correction failed (format, rewrite, edit
    # or answer), and which output of a calculation a compose step could not answer from.
    "correctionactor", "calculationinput",
    # Added in 1.0.9: a renderer's own code before it is classified, and which read of the
    # message store did not confirm a run's answer, how it ended and how the publication
    # before it was written (create or replace), and what the check after a file was staged
    # did not find.
    "renderercode", "readkind", "readoutcome", "publishoperation", "stagingcheck",
    # Added in 1.0.47: the kind of model connection behind an Ask AI block edit (its provider
    # and whether the request, the default or the classic settings chose it), and the error
    # type and parameter name a provider gave when it refused that edit's request.
    "modelprovider", "modelsource", "providererrortype", "providerparam",
    # Added in 1.0.205: the application's own activity codes, which replace the values a
    # message used to name in its text (activity logging and chat activity records).
    "activitytype", "messagetype",
    # Added in 1.0.320: how a web search provider's own run ended and why it was incomplete, and
    # whether that run was read. Before, only their lengths left (run 26, WF-09), so a search the
    # provider stopped could not be told from one that failed without a reason.
    "providerrunstatus", "providerincompletereason", "providerrunread",
})
# Comma-separated output names from a capability contract; any other text is dropped.
LOGGER_WORKFLOW_CODE_LIST_KEYS = frozenset({
    "declaredoutputs", "producedoutputs", "outputsnotproduced", "outputsofanotherkind",
    "outputsnotallowed", "validationissuecodes", "validationchecksnotpassed",
    # An accepted plan's steps in order, each a capability and its source counts (from 1.0.19).
    "stepshapes",
})
LOGGER_WORKFLOW_CODE_LIST_RE = re.compile(r"(?:[a-z][a-z0-9_]{0,79}(?:,[a-z][a-z0-9_]{0,79}){0,31})?")
# One short hash per part of a run's execution binding (binding_part_*, binding_input_*).
LOGGER_BINDING_PART_KEY_PREFIXES = ("bindingpart", "bindinginput")
LOGGER_BINDING_PART_RE = re.compile(r"[0-9a-f]{12}")


def configure_diagnostic_context_provider(provider):
    """The web owner supplies request context without importing Flask/bootstrap here."""
    global _diagnostic_context_provider
    if not callable(provider):
        raise TypeError("A diagnostic context provider must be callable.")
    _diagnostic_context_provider = provider


@contextmanager
def diagnostic_log_context(*, user_id=None, conversation_id=None):
    """Explicit, isolated correlation for non-request and background work."""
    context = dict(_diagnostic_context.get() or {})
    context.update({key: value for key, value in (
        ("user_id", user_id), ("conversation_id", conversation_id),
    ) if value})
    token = _diagnostic_context.set(context)
    try:
        yield
    finally:
        _diagnostic_context.reset(token)


def identifier_hash(value: str) -> str:
    """The full SHA-256 hex of an identifier: the value of every ``sc_<key>_hash`` field."""
    return hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()


def _email_domain_length(run: str) -> int:
    """The length of the address's domain at the start of ``run``, or 0 when it is not one.

    A domain is dot-separated labels of letters, digits and hyphens that ends in a label of
    two or more letters. Text after that last label (a sentence's full stop) is not part of it.
    """
    labels = run.split(".")
    # Every label before the last must be non-empty, so the last label is at most one past
    # the first empty one; the end offset of each label is summed once.
    first_empty = next((index for index, label in enumerate(labels) if not label), len(labels))
    ends = []
    offset = -1
    for label in labels[:first_empty + 1]:
        offset += len(label) + 1
        ends.append(offset)
    for index in range(min(first_empty, len(labels) - 1), 0, -1):
        last = labels[index]
        letters = len(last) - len(last.lstrip("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"))
        if letters >= 2:
            return ends[index - 1] + 1 + letters
    return 0


def _scrub_emails(text: str) -> str:
    if "@" not in text:
        return text
    pieces = []
    written = 0
    for match in IDENTIFIER_EMAIL_DOMAIN_RE.finditer(text):
        domain_length = _email_domain_length(match.group(0)[1:])
        start = match.start()
        while start > written and text[start - 1] in IDENTIFIER_EMAIL_LOCAL_CHARACTERS:
            start -= 1
        if not domain_length or start == match.start():
            continue
        pieces.append(text[written:start])
        pieces.append(REDACTED_EMAIL_VALUE)
        written = match.start() + 1 + domain_length
    pieces.append(text[written:])
    return "".join(pieces)


def _is_word_character(character: str) -> bool:
    return character.isalnum()


def _scrub_identifier_runs(text: str) -> str:
    pieces = []
    written = 0
    for match in IDENTIFIER_HEX_RUN_RE.finditer(text):
        run = match.group(0)
        start = match.start() + (len(run) - len(run.lstrip("-")))
        end = match.end() - (len(run) - len(run.rstrip("-")))
        if end - start < IDENTIFIER_MIN_HEX_DIGITS:
            continue
        if start > 0 and _is_word_character(text[start - 1]):
            continue
        if end < len(text) and _is_word_character(text[end]):
            continue
        # A token this scrub wrote (``id:`` and 12 hex) is not an identifier again.
        if text[max(0, start - len(IDENTIFIER_TOKEN_PREFIX)):start] == IDENTIFIER_TOKEN_PREFIX:
            continue
        value = text[start:end]
        digits = sum(character.isdigit() for character in value)
        letters = sum(character.isalpha() for character in value)
        if digits + letters < IDENTIFIER_MIN_HEX_DIGITS or not digits or not letters:
            continue
        pieces.append(text[written:start])
        pieces.append(f"{IDENTIFIER_TOKEN_PREFIX}{identifier_hash(value)[:IDENTIFIER_TOKEN_LENGTH]}")
        written = end
    if not pieces:
        return text
    pieces.append(text[written:])
    return "".join(pieces)


def scrub_identifiers(text: Any, *, keep_guids: bool = False) -> str:
    """Replace identifier-shaped runs with their hash token and emails with ``[email]``.

    ``keep_guids`` keeps identifiers (for a service's own correlation reference); email
    addresses are replaced either way.
    """
    text = _scrub_emails(str(text))
    if not keep_guids:
        text = _scrub_identifier_runs(text)
    return text


_CLEANED_EXCEPTION_CLASSES: Dict[type, type] = {}
_CLEANED_EXCEPTION_CHAIN_LIMIT = 16


def _cleaned_exception_class(exception_type: type) -> type:
    """A stand-in class with the original's name, so telemetry still shows the exception type."""
    cleaned = _CLEANED_EXCEPTION_CLASSES.get(exception_type)
    if cleaned is None:
        cleaned = type(exception_type.__name__, (Exception,), {
            "__module__": exception_type.__module__,
            "__qualname__": exception_type.__qualname__,
            "__str__": lambda self: str(self.args[0]) if self.args else "",
        })
        _CLEANED_EXCEPTION_CLASSES[exception_type] = cleaned
    return cleaned


def clean_exception(exception: Optional[BaseException], _seen=None) -> Optional[BaseException]:
    """A copy of ``exception`` and its causes whose text has had ``scrub_identifiers`` applied.

    Keeps each exception's type name, module and traceback; only the text changes. The
    original exception is not modified.
    """
    if exception is None:
        return None
    seen = _seen if _seen is not None else {}
    if id(exception) in seen:
        return seen[id(exception)]
    try:
        text = str(exception)
    except Exception:
        text = ""
    cleaned = _cleaned_exception_class(type(exception))(scrub_identifiers(text))
    cleaned.__traceback__ = exception.__traceback__
    seen[id(exception)] = cleaned
    if len(seen) < _CLEANED_EXCEPTION_CHAIN_LIMIT:
        cleaned.__cause__ = clean_exception(exception.__cause__, seen)
        cleaned.__context__ = clean_exception(exception.__context__, seen)
    cleaned.__suppress_context__ = exception.__suppress_context__
    return cleaned


def _diagnostic_hashes(extra):
    context = dict(_diagnostic_context.get() or {})
    if _diagnostic_context_provider is not None:
        context.update(_diagnostic_context_provider())
    fields = {}
    extra = extra if isinstance(extra, dict) else {}
    for key, value in extra.items():
        key_text = str(key)
        if not IDENTIFIER_KEY_RE.fullmatch(key_text) or _is_sensitive_log_key(key_text):
            continue
        if isinstance(value, str) and 0 < len(value) <= IDENTIFIER_HASH_MAX_LENGTH:
            fields[_normalize_extra_key(f"{key_text}_hash")] = identifier_hash(value)
    # The request's own user and conversation win over whatever a caller passed.
    for key in ("user_id", "conversation_id"):
        value = context.get(key) or extra.get(key)
        if isinstance(value, str) and 0 < len(value) <= IDENTIFIER_HASH_MAX_LENGTH:
            fields[f"sc_{key}_hash"] = identifier_hash(value)
    return fields


def format_error_site(frames):
    """Write ``(file, function, line)`` frames, innermost first, as one ``error_site`` text."""
    return ERROR_SITE_SEPARATOR.join(f"{file}:{function}:{line}" for file, function, line in frames)


def error_site_frames(error_site):
    """Read an ``error_site`` back into its ``(file, function, line)`` frames, innermost first.

    Raises ``ValueError`` for text ``format_error_site`` did not write.
    """
    frames = []
    for text in str(error_site).split(ERROR_SITE_SEPARATOR):
        match = ERROR_SITE_FRAME_RE.fullmatch(text)
        if match is None:
            raise ValueError(f"Not an error_site frame: {text!r}")
        frames.append((match.group(1), match.group(2), int(match.group(3))))
    return tuple(frames)


def exception_log_fields(exc, *, frames=EXCEPTION_SITE_MAX_FRAMES):
    """Identify an unexpected failure by class and application code location only.

    The exception message, arguments and local values are never read: they can carry
    request content. ``error_site`` lists the innermost application frames first as
    ``file.py:function:line``, which is enough to find the failing statement.
    """
    site = []
    traceback = getattr(exc, "__traceback__", None)
    while traceback is not None:
        code = traceback.tb_frame.f_code
        path = os.path.abspath(code.co_filename)
        if path.startswith(_APPLICATION_ROOT + os.sep):
            site.append((os.path.basename(path), code.co_name, traceback.tb_lineno))
        traceback = traceback.tb_next
    fields = {"error_type": type(exc).__name__}
    if site:
        fields["error_site"] = format_error_site(reversed(site[-max(1, int(frames)):]))
    return fields


def workflow_log_context(*, conversation_id=None, turn_id=None, run_id=None, step_id=None):
    """Correlate workflow requests without recording their raw identifiers."""
    return {
        f"{name}_hash": hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()
        for name, value in (
            ("conversation_id", conversation_id), ("turn_id", turn_id), ("run_id", run_id),
            ("step_id", step_id),
        )
        if isinstance(value, str) and value
    }


def _is_application_version(value: Any) -> bool:
    """Accept bounded three-part decimal versions without regex backtracking."""
    if not isinstance(value, str) or len(value) > LOGGER_APPLICATION_VERSION_MAX_LENGTH:
        return False
    parts = value.split(".", 2)
    return len(parts) == 3 and all(part.isdecimal() for part in parts)


def log_chat_execution_outcome(
    *, execution_path, status, outcome, conversation_id, turn_id=None, run_id=None,
    failure=None, application_version=None, attempt_index=None, message_saved=None,
):
    """Record business outcomes independently of a successful SSE/HTTP transport."""
    if execution_path not in {"direct", "orchestration"}:
        raise ValueError("Invalid chat execution path.")
    outcomes = {"completed", "partial", "failed", "waiting", "cancelled"}
    if outcome not in outcomes or status not in outcomes:
        raise ValueError("Invalid chat execution outcome.")
    failure = failure if isinstance(failure, dict) else {}
    fields = {
        **workflow_log_context(
            conversation_id=conversation_id, turn_id=turn_id, run_id=run_id,
            step_id=failure.get("step_id"),
        ),
        "execution_path": execution_path, "status": status, "outcome": outcome,
        "failure_code": failure.get("code"), "capability_id": failure.get("capability_id"),
    }
    if _is_application_version(application_version):
        fields["application_version"] = application_version
    if type(attempt_index) is int and attempt_index > 0:
        fields["attempt_index"] = attempt_index
    if type(message_saved) is bool:
        fields["message_saved"] = message_saved
    log_event(
        "[CHAT_EXECUTION] Execution outcome recorded.",
        extra=fields,
        level=logging.WARNING if outcome in {"failed", "partial"} else logging.INFO,
    )


def _format_message(message: Any, message_args: Optional[Tuple[Any, ...]] = None) -> str:
    """Support legacy printf-style rendering while preserving plain strings."""
    message_text = str(message)
    if not message_args:
        return message_text

    try:
        return message_text % message_args
    except Exception:
        rendered_args = ", ".join(str(arg) for arg in message_args)
        return f"{message_text} {rendered_args}"


def _normalize_log_key(key: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(key or "").strip().lower())


def _is_sensitive_log_key(key: Any) -> bool:
    normalized_key = _normalize_log_key(key)
    if not normalized_key:
        return False
    if normalized_key in SENSITIVE_LOG_KEY_EXACT:
        return True
    return any(fragment in normalized_key for fragment in SENSITIVE_LOG_KEY_FRAGMENTS)


def _is_sensitive_external_event_key(key: Any) -> bool:
    normalized_key = _normalize_log_key(key)
    if not normalized_key:
        return False
    if normalized_key.endswith("hash"):
        return False
    return (
        _is_sensitive_log_key(key)
        or any(fragment in normalized_key for fragment in EXTERNAL_EVENT_SENSITIVE_KEY_FRAGMENTS)
    )


def _is_safe_log_text_key(key: Any) -> bool:
    return _normalize_log_key(key) in LOGGER_SAFE_TEXT_KEYS


def sanitize_log_message(message: Any) -> str:
    """Redact secret-like values from log messages while preserving diagnostic text."""
    message_text = str(message)
    message_text = SECRET_ASSIGNMENT_RE.sub(
        lambda match: f"{match.group(1)}={REDACTED_LOG_VALUE}",
        message_text,
    )
    message_text = AUTHORIZATION_VALUE_RE.sub(
        lambda match: f"{match.group(1)} {REDACTED_LOG_VALUE}",
        message_text,
    )
    message_text = LOG_CONTROL_CHAR_RE.sub(" ", message_text)
    # No-ops after the regex above; they make its line-break removal visible to static analysis.
    message_text = message_text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    if len(message_text) > MAX_LOG_STRING_LENGTH:
        return f"{message_text[:MAX_LOG_STRING_LENGTH]}... [truncated]"
    return message_text


def sanitize_log_properties(value: Any, _depth: int = 0) -> Any:
    """Return a copy of structured log properties with secret-bearing fields redacted."""
    if _depth > 8:
        return "[truncated: nested value too deep]"

    if value is None or isinstance(value, (int, float, bool)):
        return value

    if isinstance(value, str):
        return sanitize_log_message(value)

    if isinstance(value, dict):
        sanitized = {}
        for key, item in value.items():
            key_text = str(key)
            if key_text in SQL_CONTEXT_KEYS:
                if valid_sql_context_property(key_text, item):
                    sanitized[key_text] = item
                continue
            if _is_sensitive_log_key(key_text):
                sanitized[key_text] = REDACTED_LOG_VALUE
            else:
                sanitized[key_text] = sanitize_log_properties(item, _depth=_depth + 1)
        return sanitized

    if isinstance(value, (list, tuple, set)):
        return [sanitize_log_properties(item, _depth=_depth + 1) for item in value]

    return sanitize_log_message(value)


def _normalize_extra_key(key: Any) -> str:
    normalized_key = re.sub(r"[^A-Za-z0-9_]", "_", str(key or "").strip())[:80]
    normalized_key = normalized_key.strip("_") or "value"
    normalized_key = f"sc_{normalized_key}"
    if normalized_key in LOG_RECORD_RESERVED_ATTRS:
        normalized_key = f"sc_property_{normalized_key}"
    return normalized_key


def _logger_safe_scalar(value: Any) -> Any:
    if value is None or isinstance(value, (int, float, bool)):
        return value
    return type(value).__name__


def _build_logger_extra(
    message: Any,
    extra: Optional[Dict[str, Any]] = None,
    *,
    scrub: bool = True,
) -> Optional[Dict[str, Any]]:
    """Build log-record properties, keeping only sanitized allowlisted diagnostic text.

    ``scrub`` replaces identifiers in the text that leaves (the message and kept-text values,
    see ``scrub_identifiers``). Only ``[debug]`` traces pass ``scrub=False``: an administrator
    turns them on deliberately, for a limited time, to see the values themselves.
    """
    message_text = sanitize_log_message(message or "")
    if scrub:
        message_text = scrub_identifiers(message_text)
    logger_extra: Dict[str, Any] = {
        "sc_message": message_text[:MAX_LOG_STRING_LENGTH],
        "sc_message_length": len(str(message or "")),
    }

    if isinstance(extra, dict):
        for key, value in extra.items():
            normalized_key = _normalize_extra_key(key)
            if key in SQL_CONTEXT_KEYS:
                if valid_sql_context_property(key, value):
                    logger_extra[normalized_key] = value
                continue
            if _is_sensitive_log_key(key):
                logger_extra[f"{normalized_key}_present"] = value is not None
                continue
            diagnostic_key = _normalize_log_key(key)
            if diagnostic_key in {"sqlstate", "sqlengine", "sqlnativeerror"}:
                if (
                    (diagnostic_key == "sqlstate" and valid_sqlstate(value))
                    or (diagnostic_key == "sqlengine" and type(value) is str and value in SQL_ENGINES)
                    or (diagnostic_key == "sqlnativeerror" and valid_native_error(value))
                ):
                    logger_extra[normalized_key] = value
                continue
            if isinstance(value, dict):
                logger_extra[f"{normalized_key}_count"] = len(value)
            elif isinstance(value, (list, tuple, set)):
                logger_extra[f"{normalized_key}_count"] = len(value)
            elif isinstance(value, str):
                logger_extra[f"{normalized_key}_length"] = len(value)
                diagnostic_key = _normalize_log_key(key)
                if diagnostic_key in LOGGER_WORKFLOW_HASH_KEYS:
                    if re.fullmatch(r"[0-9a-f]{64}", value):
                        logger_extra[normalized_key] = value
                elif key in ASSIST_DIAGNOSTIC_TEXT:
                    if value in ASSIST_DIAGNOSTIC_TEXT[key]:
                        logger_extra[normalized_key] = value
                elif diagnostic_key in LOGGER_WORKFLOW_CODE_KEYS:
                    if re.fullmatch(r"[a-z][a-z0-9_]{0,79}", value):
                        logger_extra[normalized_key] = value
                elif diagnostic_key in LOGGER_WORKFLOW_CODE_LIST_KEYS:
                    if LOGGER_WORKFLOW_CODE_LIST_RE.fullmatch(value):
                        logger_extra[normalized_key] = value
                elif diagnostic_key.startswith(LOGGER_BINDING_PART_KEY_PREFIXES):
                    if LOGGER_BINDING_PART_RE.fullmatch(value):
                        logger_extra[normalized_key] = value
                elif diagnostic_key == "applicationversion":
                    if _is_application_version(value):
                        logger_extra[normalized_key] = value
                elif diagnostic_key == "exceptiontype":
                    # A class name identifies code, not content; anything else stays a length.
                    if EXCEPTION_TYPE_NAME_RE.fullmatch(value):
                        logger_extra[normalized_key] = value
                elif _is_safe_log_text_key(key):
                    kept_text = sanitize_log_message(value)
                    if scrub:
                        kept_text = scrub_identifiers(
                            kept_text, keep_guids=diagnostic_key in SERVICE_CORRELATION_TEXT_KEYS,
                        )
                    logger_extra[normalized_key] = kept_text[:LOGGER_SAFE_TEXT_MAX_LENGTH]
            else:
                logger_extra[normalized_key] = _logger_safe_scalar(value)

    logger_extra.update(_diagnostic_hashes(extra))
    return logger_extra


def _normalize_event_name(event_name: Any) -> str:
    normalized_name = re.sub(r"[^A-Za-z0-9_.-]", "_", str(event_name or "").strip())[:100]
    return normalized_name.strip("._-") or "simplechat_event"


def _normalize_external_event_key(key: Any) -> str:
    normalized_key = re.sub(r"[^A-Za-z0-9_]", "_", str(key or "").strip())[:80]
    normalized_key = normalized_key.strip("_") or "value"
    return f"sc_event_{normalized_key}"


def _normalize_external_event_value(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, bool) or isinstance(value, (int, float)):
        return value
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, str):
        return sanitize_log_message(value)[:MAX_EXTERNAL_EVENT_STRING_LENGTH]
    if isinstance(value, dict):
        return len(value)
    if isinstance(value, (list, tuple, set)):
        return len(value)
    return type(value).__name__


def _build_external_event_extra(
    event_name: str,
    extra: Optional[Dict[str, Any]] = None,
    allowed_sensitive_dimensions: Optional[Tuple[str, ...]] = None,
) -> Dict[str, Any]:
    event_extra: Dict[str, Any] = {
        "sc_event_name": event_name,
    }
    allowed_sensitive_keys = {
        _normalize_log_key(key)
        for key in (allowed_sensitive_dimensions or ())
        if _normalize_log_key(key)
    }

    if isinstance(extra, dict):
        for key, value in extra.items():
            normalized_key = _normalize_external_event_key(key)
            if (
                _is_sensitive_external_event_key(key)
                and _normalize_log_key(key) not in allowed_sensitive_keys
            ):
                event_extra[f"{normalized_key}_present"] = value is not None
                continue
            event_extra[normalized_key] = _normalize_external_event_value(value)

    return event_extra


def _load_logging_settings() -> Dict[str, Any]:
    """Read shared settings without recursively logging a cache failure."""
    if getattr(_logging_settings_load_state, 'active', False):
        return {}

    _logging_settings_load_state.active = True
    try:
        cache = app_settings_cache.get_settings_cache()
        if isinstance(cache, dict):
            return cache
    except Exception:
        pass  # Load settings without the cache below.
    finally:
        _logging_settings_load_state.active = False

    return {}


def _emit_debug_message(
    settings: Dict[str, Any],
    message: str,
    category: str,
    flush: bool,
    details: Optional[Dict[str, Any]] = None,
) -> None:
    if settings.get('enable_debug_logging', False):
        safe_message = sanitize_log_message(message)
        debug_msg = f"[DEBUG] [{category}]: {safe_message}"
        if details:
            safe_details = sanitize_log_properties(details)
            details_str = ", ".join(f"{key}={value}" for key, value in safe_details.items())
            debug_msg += f" ({details_str})"
        print(debug_msg, flush=flush)


# --- Orchestration Harness Telemetry Logging (from 0.261.514) ---------------------------
#
# The orchestration harness writes two kinds of record. A summary record is one per turn,
# per attempt or per decision, and every failure or refusal is written as a warning: those
# are always sent. A detail record is one per model call, per step or per plan binding;
# in a test run of 100 turns they were about a third of everything the application sent
# to Application Insights. They are sent only while the administrator has this setting on,
# which has the same turnoff timer as debug logging.
#
# The rule is applied here, where every record passes, so no call site decides it:
# a record of the harness below WARNING is a detail record unless it is named a summary.
#
# A record is held back only on a saved setting. The application's settings always hold
# the switch (its default is off), so a snapshot without it means the settings could not
# be read, or belong to a caller that supplies its own: then nothing is held back.
HARNESS_TELEMETRY_SETTING = 'enable_orchestration_harness_telemetry'
HARNESS_RECORD_PREFIX = '[ORCHESTRATION'
HARNESS_SUMMARY_RECORDS = (
    '[ORCHESTRATION] Initial planning question saved.',
    '[ORCHESTRATION_PLANNER] Resolved request with saved memory context.',
    '[ORCHESTRATION_PROGRESS] Progress recorded.',
    '[ORCHESTRATION_LEDGER] Turn recorded.',
    # A run the scheduler selected and could not move (from 1.0.324): rare, and each one is a
    # place another due run did not get.
    '[ORCHESTRATION_RUNS] The scheduler selected a run it could not continue.',
)


def is_harness_detail_record(message: Any, level: int) -> bool:
    """Whether a record is one of the harness's detail records."""
    return (
        isinstance(message, str) and type(level) is int and level < logging.WARNING
        and message.startswith(HARNESS_RECORD_PREFIX)
        and not message.startswith(HARNESS_SUMMARY_RECORDS)
    )


def is_harness_telemetry_enabled() -> bool:
    """Whether the harness's detail records are sent, in the current settings snapshot."""
    return bool(_load_logging_settings().get(HARNESS_TELEMETRY_SETTING, True))


# --- Cosmos Throughput Telemetry Logging (from 0.261.514) --------------------------------
#
# The Cosmos throughput check runs in the background all day and wrote three records for
# every request it made to Azure Resource Manager: about a third of everything the
# application sent in one three-hour test run. Those per-request records are sent only
# while the administrator has this setting on. Each refresh, each throughput change and
# each failure is always written. The check's own log helper applies the rule. As for the
# harness switch, a settings snapshot that does not hold this one holds nothing back.
COSMOS_THROUGHPUT_TELEMETRY_SETTING = 'enable_cosmos_throughput_telemetry'


def is_cosmos_throughput_telemetry_enabled() -> bool:
    """Whether the throughput check's per-request records are sent, in the current settings snapshot."""
    return bool(_load_logging_settings().get(COSMOS_THROUGHPUT_TELEMETRY_SETTING, True))


def is_debug_enabled() -> bool:
    """Check if debug logging is enabled in the current settings snapshot."""
    settings = _load_logging_settings()
    return bool(settings.get('enable_debug_logging', False))


def log_assist_debug(properties):
    """Send content-free Ask AI diagnostics to both sinks only while debug logging is enabled."""
    if not is_debug_enabled():
        return
    safe = safe_assist_diagnostics(properties)
    if 'assist_surface' not in safe or 'assist_event' not in safe:
        return
    if safe['assist_surface'] == 'workflow':
        log_event('[WORKFLOW_ASSIST] Ask AI diagnostic', extra=safe)
    else:
        log_event('[EDITOR_ASSIST] Ask AI diagnostic', extra=safe)


def _get_appinsights_debug_logger() -> Optional[logging.Logger]:
    """Return a logger that can emit DEBUG traces without widening parent logger levels."""
    base_logger = get_appinsights_logger()
    if not base_logger:
        return None

    base_name = base_logger.name or 'root'
    debug_logger_name = 'appinsights.debug' if base_name == 'root' else f"{base_name}.debug"
    debug_logger = logging.getLogger(debug_logger_name)
    debug_logger.setLevel(logging.DEBUG)
    return debug_logger


def _emit_appinsights_debug_trace(
    message: str,
    category: str,
    details: Optional[Dict[str, Any]] = None,
) -> None:
    """Send a tagged debug trace to App Insights when Azure Monitor logging is configured."""
    if not _azure_monitor_configured:
        return

    debug_logger = _get_appinsights_debug_logger()
    if not debug_logger:
        return

    trace_properties = sanitize_log_properties(dict(details or {}))
    trace_properties.setdefault('debug_tag', '[debug]')
    trace_properties.setdefault('debug_category', category)
    trace_message = sanitize_log_message(f"[debug] [{category}] {message}")
    # Debug traces keep their identifiers (explicit bypass of the identifier scrub).
    logger_extra = _build_logger_extra(trace_message, trace_properties, scrub=False)

    try:
        # Use a child logger so DEBUG traces can flow to App Insights even when the
        # parent logger stays at INFO to avoid broad third-party debug noise.
        debug_logger.debug(LOGGER_DEBUG_MESSAGE, extra=logger_extra, stacklevel=3)
    except Exception:
        pass  # Debug logging is best effort.


def debug_print(message: Any, *args: Any, category: str = "INFO", **kwargs: Any) -> None:
    """Emit debug-only console output and forward a tagged App Insights trace when available."""
    flush = kwargs.pop('flush', False)
    details = sanitize_log_properties(kwargs) if kwargs else None
    formatted_message = sanitize_log_message(_format_message(message, args))
    settings = _load_logging_settings()

    _emit_debug_message(settings, formatted_message, category, flush, details)
    if not settings.get('enable_debug_logging', False):
        return

    _emit_appinsights_debug_trace(formatted_message, category, details)


def get_appinsights_logger():
    """
    Return the logger configured for Azure Monitor, or None if not set up.
    """
    global _appinsights_logger
    if _appinsights_logger is not None:
        return _appinsights_logger
    
    # Return standard logger if Azure Monitor is configured
    if _azure_monitor_configured:
        return logging.getLogger('azure_monitor')
    
    return None


def get_appinsights_runtime_state() -> Dict[str, bool]:
    """Report how Application Insights was wired when this process started.

    The settings document records what an administrator asked for; this reports
    what the running process is doing. The two differ until the App Service
    restarts, because ``setup_appinsights_logging`` configures the exporter and the
    global logger once, at startup. Only booleans are returned, so the connection
    string itself never leaves the server.
    """
    return {
        'connection_configured': bool(os.environ.get('APPLICATIONINSIGHTS_CONNECTION_STRING')),
        'exporter_configured': bool(_azure_monitor_configured),
        'global_logging_active': (
            _appinsights_logger is not None and _appinsights_logger is logging.getLogger()
        ),
    }

# --- Logging function for Application Insights ---
def log_event(
    message: Any,
    extra: Optional[Dict[str, Any]] = None,
    level: int = logging.INFO,
    includeStack: bool = False,
    stacklevel: int = 2,
    exceptionTraceback: bool = None,
    debug_only: bool = False,
    category: str = "INFO",
    flush: bool = False,
    message_args: Optional[Tuple[Any, ...]] = None,
) -> None:
    """
    Log an event to Azure Monitor Application Insights with flexible options.

    Args:
        message (str): The log message.
        extra (dict, optional): Custom properties to include as structured logging.
        level (int, optional): Logging level (e.g., logging.INFO, logging.ERROR, etc.).
        includeStack (bool, optional): If True, includes the current stack trace in the log.
        stacklevel (int, optional): How many levels up the stack to report as the source.
        exceptionTraceback (Any, optional): If set to True, includes exception traceback.
        debug_only (bool, optional): If True, emit debug-gated console output and a
            tagged Application Insights debug trace when the exporter is configured.
        category (str, optional): Category label used for debug-only console output.
        flush (bool, optional): Flush console output immediately for debug-only output.
        message_args (tuple, optional): Optional printf-style formatting arguments.
    """
    try:
        formatted_message = sanitize_log_message(_format_message(message, message_args))
        safe_extra = sanitize_log_properties(extra) if extra else None
        cache = _load_logging_settings()

        if (
            not debug_only and is_harness_detail_record(formatted_message, level)
            and not cache.get(HARNESS_TELEMETRY_SETTING, True)
        ):
            # A harness detail record while Orchestration Harness Telemetry Logging is off.
            return

        if debug_only:
            _emit_debug_message(cache, formatted_message, category, flush, safe_extra)
            if cache.get('enable_debug_logging', False):
                _emit_appinsights_debug_trace(formatted_message, category, safe_extra)
            return

        cache = cache or None

        # Get logger - use Azure Monitor logger if configured, otherwise standard logger
        logger = get_appinsights_logger()
        if not logger:
            print(f"[LOG] {formatted_message} -- {safe_extra}")
            logger = logging.getLogger('standard')
            if not logger.handlers:
                logger.addHandler(logging.StreamHandler())
                logger.setLevel(logging.INFO)

        # Enhanced exception handling for Application Insights
        # When exceptionTraceback=True, ensure we capture full exception context
        exc_info_to_use = exceptionTraceback

        # For ERROR level logs with exceptionTraceback=True, always log as exception
        if level >= logging.ERROR and exceptionTraceback:
            if logger and hasattr(logger, 'exception'):
                if cache and cache.get('enable_debug_logging', False):
                    print(f"[DEBUG][ERROR][Log] {formatted_message} -- {safe_extra if safe_extra else 'No Extra Dimensions'}")
                # Use logger.exception() for better exception capture in Application Insights
                logger.exception(
                    LOGGER_EVENT_MESSAGE,
                    extra=_build_logger_extra(formatted_message, safe_extra),
                    stacklevel=stacklevel,
                    stack_info=includeStack,
                    exc_info=True,
                )
                return
            else:
                # Fallback to standard logging with exc_info
                exc_info_to_use = True

        # Mirror structured events to stdout when debug logging is enabled.
        if cache and cache.get('enable_debug_logging', False):
            print(f"[DEBUG][Log] {formatted_message} -- {safe_extra if safe_extra else 'No Extra Dimensions'}")  # Debug print to console
        logger.log(
            level,
            LOGGER_EVENT_MESSAGE,
            extra=_build_logger_extra(formatted_message, safe_extra),
            stacklevel=stacklevel,
            stack_info=includeStack,
            exc_info=exc_info_to_use,
        )

        # For Azure Monitor, ensure exception-level logs are properly categorized
        if level >= logging.ERROR and _azure_monitor_configured:
            # Add a debug print to verify exception logging is working
            print(f"[AZURE_MONITOR][ERROR] Exception logged: {formatted_message[:100]}...")

    except Exception as e:
        # Fallback to basic logging if anything fails
        try:
            fallback_logger = logging.getLogger('fallback')
            if not fallback_logger.handlers:
                fallback_logger.addHandler(logging.StreamHandler())
                fallback_logger.setLevel(logging.INFO)

            fallback_logger.log(
                level,
                LOGGER_FALLBACK_MESSAGE,
                extra=_build_logger_extra(
                    formatted_message,
                    {
                        "fallback_error_type": type(e).__name__,
                        "fallback_error": sanitize_log_message(e),
                        "extra": safe_extra or {},
                    },
                ),
            )
        except Exception:
            # If even basic logging fails, print to console
            print(LOGGER_FALLBACK_MESSAGE)
            if safe_extra:
                print("[LOG] Extra dimensions were redacted for logging safety.")


def log_external_event(
    event_name: str,
    extra: Optional[Dict[str, Any]] = None,
    level: int = logging.INFO,
    allowed_sensitive_dimensions: Optional[Tuple[str, ...]] = None,
) -> None:
    """
    Emit a privacy-safe, queryable telemetry event for Azure Monitor automation.

    Unlike general-purpose log_event records, this helper preserves explicitly
    safe string dimensions so scheduled query alerts and downstream automation
    can filter by event name and categorical fields.
    """
    normalized_event_name = _normalize_event_name(event_name)
    event_extra = _build_external_event_extra(
        normalized_event_name,
        extra,
        allowed_sensitive_dimensions=allowed_sensitive_dimensions,
    )

    try:
        logger = get_appinsights_logger()
        if not logger:
            logger = logging.getLogger('standard')
            if not logger.handlers:
                logger.addHandler(logging.StreamHandler())
                logger.setLevel(logging.INFO)

        logger.log(
            level,
            LOGGER_EXTERNAL_EVENT_MESSAGE,
            extra=event_extra,
            stacklevel=2,
        )
    except Exception as exc:
        log_event(
            "[APP_INSIGHTS] Failed to emit external telemetry event.",
            extra={
                "event_name": normalized_event_name,
                "error_type": type(exc).__name__,
            },
            level=logging.ERROR,
        )

# Records this module builds already carry scrubbed text (or, for debug traces, deliberately do not).
_SELF_BUILT_RECORD_MESSAGES = frozenset({
    LOGGER_EVENT_MESSAGE, LOGGER_DEBUG_MESSAGE, LOGGER_FALLBACK_MESSAGE, LOGGER_EXTERNAL_EVENT_MESSAGE,
})
_EXPORT_HANDLER_MODULE_PREFIXES = ("opentelemetry", "azure.monitor")


class IdentifierScrubFilter(logging.Filter):
    """Send the Application Insights exporter a copy of each record with its text scrubbed.

    Direct ``logging`` calls, and third-party loggers when global logging is on, reach the
    exporter with their text as written: such a record is rendered once, scrubbed, and sent
    without its arguments. Any record that carries an exception, ``log_event``'s included,
    is sent with ``clean_exception`` of it, so the exception's text (the telemetry message and
    the last line of its stack) follows the same rule. The handler gets a copy; other
    handlers see the original. Never rejects a record.
    """

    def filter(self, record: logging.LogRecord):
        try:
            replacement = None
            if record.msg not in _SELF_BUILT_RECORD_MESSAGES:
                rendered = record.getMessage()
                scrubbed = scrub_identifiers(rendered)
                if scrubbed != rendered or record.args:
                    replacement = copy.copy(record)
                    replacement.msg = scrubbed
                    replacement.args = None
            exc_info = record.exc_info
            if isinstance(exc_info, tuple) and len(exc_info) == 3 and exc_info[1] is not None:
                cleaned = clean_exception(exc_info[1])
                replacement = replacement or copy.copy(record)
                replacement.exc_info = (type(cleaned), cleaned, exc_info[2])
                replacement.exc_text = None
            return replacement or True
        except Exception:
            return True  # A record that cannot be rendered is left to the handler as it was.


def attach_identifier_scrub_filter(logger: Optional[logging.Logger] = None) -> int:
    """Add the identifier filter to the Application Insights export handlers on ``logger``.

    ``configure_azure_monitor`` attaches its handler to the root logger. Returns how many
    handlers carry the filter afterwards; calling it again adds no second filter.
    """
    logger = logger if logger is not None else logging.getLogger()
    attached = 0
    for handler in logger.handlers:
        if not type(handler).__module__.startswith(_EXPORT_HANDLER_MODULE_PREFIXES):
            continue
        if not any(isinstance(existing, IdentifierScrubFilter) for existing in handler.filters):
            handler.addFilter(IdentifierScrubFilter())
        attached += 1
    return attached


# --- Modern Azure Monitor Application Insights setup ---
def setup_appinsights_logging(settings):
    """
    Set up Azure Monitor Application Insights using the modern OpenTelemetry approach.
    This replaces the deprecated opencensus implementation.
    """
    global _appinsights_logger, _azure_monitor_configured
    
    try:
        enable_global = bool(settings and settings.get('enable_appinsights_global_logging', False))
    except Exception as e:
        print(f"[AZURE_MONITOR] Could not check global logging setting: {e}")
        enable_global = False

    connectionString = os.environ.get('APPLICATIONINSIGHTS_CONNECTION_STRING')
    if not connectionString:
        print("[AZURE_MONITOR] No connection string found - skipping Application Insights setup")
        return

    try:
        # Configure Azure Monitor with OpenTelemetry
        # This automatically sets up logging, tracing, and metrics
        configure_azure_monitor(
            connection_string=connectionString,
            enable_live_metrics=True,  # Enable live metrics for real-time monitoring
            disable_offline_storage=True,  # Disable offline storage to prevent issues
        )
        
        _azure_monitor_configured = True
        # The web app, the scheduler and an admin settings save all configure logging here.
        quiet_azure_sdk_loggers()
        attach_identifier_scrub_filter()

        # Set up logger with proper exception handling
        if enable_global:
            logger = logging.getLogger()
            logger.setLevel(logging.INFO)
            _appinsights_logger = logger
            print("[AZURE_MONITOR] Application Insights enabled globally")
        else:
            logger = logging.getLogger('azure_monitor')
            logger.setLevel(logging.INFO)
            _appinsights_logger = logger
            print("[AZURE_MONITOR] Application Insights enabled for 'azure_monitor' logger")
            
        # Test that exception logging is working
        print("[AZURE_MONITOR] Testing exception capture...")
        try:
            raise Exception("Test exception for Azure Monitor validation")
        except Exception as test_e:
            logger.error("Test exception logged successfully", exc_info=True)
            print("[AZURE_MONITOR] Exception capture test completed")
    
    except Exception as e:
        print(f"[AZURE_MONITOR] Failed to setup Application Insights: {e}")
        _azure_monitor_configured = False
        # Don't re-raise the exception, just continue without Application Insights


# Loggers of the Azure SDK that write a record for every request they send or receive. With
# Application Insights on the root logger at INFO, run 17 (1.0.51) sent 5.3 million of their
# records in 2 h 17 min: every Cosmos DB, Search and identity request, and each telemetry
# export, which itself logged its own upload. The application's own records were 26,000.
# Their warnings and errors still reach Application Insights (from 1.0.61).
AZURE_SDK_REQUEST_LOGGERS = (
    'azure.core.pipeline.policies.http_logging_policy',
    'azure.monitor.opentelemetry.exporter',
    'azure.identity',
    'azure.cosmos',
)


def quiet_azure_sdk_loggers():
    """Keep the Azure SDK's per-request records out of the logs; warnings and errors stay.

    Called after the root logger is configured, because Azure Monitor sets the root logger to
    INFO and every logger left unset inherits it.
    """
    for name in AZURE_SDK_REQUEST_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


def ensure_console_error_logging(logger):
    """
    Guarantee that a logger writes ERROR records to stderr.

    Flask only attaches its own stderr handler when ``logging.Logger`` finds no
    level handler anywhere up the hierarchy. ``configure_azure_monitor`` attaches
    a handler to the root logger, which also turns ``logging.basicConfig`` into a
    no-op, so unhandled request tracebacks are delivered to Application Insights
    and never printed. On App Service that leaves nothing but the access-log line
    in the container log, which makes 500s effectively invisible.

    The handler is attached to the supplied logger rather than to root, and is
    pinned at ERROR, so library DEBUG output is never echoed to the console.

    Args:
        logger (logging.Logger): Logger to attach the stderr handler to,
            typically ``app.logger``.

    Returns:
        logging.Handler: The console handler now attached to the logger, or
        ``None`` when no logger was supplied.

    Raises:
        None: Handler setup failures are reported and swallowed so that logging
        configuration can never prevent the application from starting.
    """
    if logger is None:
        return None

    try:
        for existing_handler in logger.handlers:
            if getattr(existing_handler, CONSOLE_ERROR_HANDLER_ATTRIBUTE, False):
                return existing_handler

        console_handler = logging.StreamHandler(sys.stderr)
        console_handler.setLevel(logging.ERROR)
        console_handler.setFormatter(logging.Formatter(CONSOLE_ERROR_LOG_FORMAT))
        setattr(console_handler, CONSOLE_ERROR_HANDLER_ATTRIBUTE, True)
        logger.addHandler(console_handler)

        # A logger left at NOTSET defers to the root level, which Azure Monitor
        # may have raised above ERROR, so pin it low enough to emit tracebacks.
        if logger.level == logging.NOTSET or logger.level > logging.ERROR:
            logger.setLevel(logging.ERROR)

        return console_handler
    except Exception as handler_error:
        print(f"[AZURE_MONITOR] Failed to attach console error handler: {handler_error}")
        return None
