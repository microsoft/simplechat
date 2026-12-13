#!/usr/bin/env python3
# test_log_event_identifier_privacy.py
"""
Functional test for identifier privacy in telemetry records.
Version: 1.0.196
Implemented in: 1.0.196

This test ensures that a record leaving for Application Insights carries no raw identifier:
an id or an email in a message, in a kept-text value or in exception text is replaced, every
``*_id`` key in ``extra`` leaves as ``sc_<key>_hash`` (the full SHA-256 the support export and
the run queries match on), a record logged directly through ``logging`` gets the same
treatment from the export handler's filter, and only ``[debug]`` traces keep their values.

Also from 1.0.196: one rule recognises an id however it is written (with dashes, without, or
cut short), and an exception a record carries reaches the exporter with its text, and its
causes' text, cleaned by the same rule.
"""

import hashlib
import logging
import re
import sys
import time
import traceback
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.insert(0, str(APP))
sys.path.insert(0, str(ROOT / "functional_tests"))

import functions_appinsights as telemetry  # noqa: E402

# Synthetic values only: never a real identifier.
USER_ID = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
CONVERSATION_ID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
AGENT_ID = "12345678-9abc-4def-8123-456789abcdef"
EMAIL = "someone.example@example.com"
GUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def _sha(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _token(value):
    return f"id:{_sha(value)[:12]}"


def _record_text(record):
    """Every property a record hands to the exporter, as text."""
    properties = {key: value for key, value in vars(record).items() if key.startswith("sc_")}
    return " ".join([record.getMessage(), *(str(value) for value in properties.values())])


@pytest.fixture
def sent(monkeypatch, caplog):
    """The records log_event hands to the Application Insights logger."""
    logger = logging.getLogger("test.telemetry.identifier_privacy")
    monkeypatch.setattr(telemetry, "get_appinsights_logger", lambda: logger)
    monkeypatch.setattr(telemetry, "_load_logging_settings", lambda: {})
    monkeypatch.setattr(telemetry, "_diagnostic_context_provider", None)
    caplog.set_level(logging.DEBUG, logger=logger.name)

    def records():
        found = [record for record in caplog.records if record.name == logger.name]
        caplog.clear()
        return found

    return records


def test_message_kept_text_and_exception_text_leave_without_ids(sent):
    """An id or an email anywhere in text that leaves is replaced; the id by its hash token."""
    try:
        raise ValueError(f"lookup failed for partition {USER_ID} owned by {EMAIL}")
    except ValueError as exc:
        telemetry.log_event(
            f"Built message for user {USER_ID} ({EMAIL}) in {CONVERSATION_ID}",
            extra={"error": str(exc), "reason": f"agent {AGENT_ID}", "status": "failed"},
            level=logging.ERROR,
        )
    [record] = sent()
    text = _record_text(record)
    assert not GUID_RE.search(text), text
    assert not EMAIL_RE.search(text), text
    assert record.sc_message == (
        f"Built message for user {_token(USER_ID)} ([email]) in {_token(CONVERSATION_ID)}"
    )
    assert record.sc_error == f"lookup failed for partition {_token(USER_ID)} owned by [email]"
    assert record.sc_reason == f"agent {_token(AGENT_ID)}"
    assert record.sc_status == "failed"
    # The token is a prefix of the hash a query computes from the id itself.
    assert _sha(USER_ID).startswith(_token(USER_ID)[3:])


def test_every_id_key_leaves_as_its_full_hash(sent):
    """Any extra key ending in _id is hashed by the logger; names and emails leave as lengths."""
    telemetry.log_event(
        "[SK_LOADER] Using agent from request",
        extra={
            "user_id": USER_ID,
            "conversation_id": CONVERSATION_ID,
            "agent_id": AGENT_ID,
            "workflow_id": "workflow-one",
            "agent_name": "A user-written agent name",
            "user_email": EMAIL,
            "group_ids": [USER_ID],
            "access_token_id": "not-hashed",
        },
    )
    [record] = sent()
    assert record.sc_user_id_hash == _sha(USER_ID)
    assert record.sc_conversation_id_hash == _sha(CONVERSATION_ID)
    assert record.sc_agent_id_hash == _sha(AGENT_ID)
    assert record.sc_workflow_id_hash == _sha("workflow-one")
    assert record.sc_agent_name_length == len("A user-written agent name")
    assert not hasattr(record, "sc_agent_name")
    assert record.sc_user_email_length == len(EMAIL)
    assert record.sc_group_ids_count == 1
    # A credential-named key is never hashed: it leaves only as a presence flag.
    assert record.sc_access_token_id_present is True
    assert not hasattr(record, "sc_access_token_id_hash")
    text = _record_text(record)
    assert not GUID_RE.search(text) and not EMAIL_RE.search(text), text


def test_the_request_identity_wins_over_a_caller_value(sent, monkeypatch):
    """The request's own user and conversation hashes are kept as before."""
    monkeypatch.setattr(
        telemetry, "_diagnostic_context_provider",
        lambda: {"user_id": USER_ID, "conversation_id": CONVERSATION_ID},
    )
    telemetry.log_event("[TEST] Request record", extra={"user_id": AGENT_ID})
    [record] = sent()
    assert record.sc_user_id_hash == _sha(USER_ID)
    assert record.sc_conversation_id_hash == _sha(CONVERSATION_ID)


def test_service_correlation_ids_stay_readable_but_emails_do_not(sent):
    """A service's own reference keeps its GUID so a support ticket can quote it."""
    telemetry.log_event(
        "[TEST] Service reference",
        extra={"provider_request_id": f"{AGENT_ID} {EMAIL}", "job_id": AGENT_ID},
    )
    [record] = sent()
    assert record.sc_provider_request_id == f"{AGENT_ID} [email]"
    assert record.sc_job_id == AGENT_ID
    assert record.sc_job_id_hash == _sha(AGENT_ID)


def test_debug_traces_keep_their_values(monkeypatch, caplog):
    """[debug] rows are the explicit bypass: an administrator turns them on to see values."""
    logger = logging.getLogger("test.telemetry.identifier_privacy.debug")
    monkeypatch.setattr(telemetry, "_azure_monitor_configured", True)
    monkeypatch.setattr(telemetry, "_get_appinsights_debug_logger", lambda: logger)
    monkeypatch.setattr(telemetry, "_diagnostic_context_provider", None)
    caplog.set_level(logging.DEBUG, logger=logger.name)
    telemetry._emit_appinsights_debug_trace(f"user {USER_ID}", "TEST", {"reason": EMAIL})
    [record] = [record for record in caplog.records if record.name == logger.name]
    assert USER_ID in record.sc_message
    assert record.sc_reason == EMAIL


def _export_handler_class():
    """A stand-in for the OpenTelemetry handler configure_azure_monitor attaches."""
    return type(
        "LoggingHandler",
        (logging.Handler,),
        {"__module__": "opentelemetry.sdk._logs._internal", "emit": lambda self, record: self.seen.append(record)},
    )


def test_direct_logger_records_are_scrubbed_by_the_export_handler_filter():
    """A plain logging call reaches the exporter with the same replacement."""
    logger = logging.getLogger("test.telemetry.identifier_privacy.direct")
    logger.propagate = False
    logger.setLevel(logging.INFO)
    export_handler = _export_handler_class()()
    export_handler.seen = []
    console_handler = logging.NullHandler()
    logger.addHandler(export_handler)
    logger.addHandler(console_handler)
    try:
        assert telemetry.attach_identifier_scrub_filter(logger) == 1
        # Attaching twice adds no second filter.
        assert telemetry.attach_identifier_scrub_filter(logger) == 1
        assert len(export_handler.filters) == 1 and not console_handler.filters
        logger.warning("Failed for user %s (%s)", USER_ID, EMAIL)
        logger.error(f"Unexpected error for conversation {CONVERSATION_ID}")
        first, second = export_handler.seen
        assert first.getMessage() == f"Failed for user {_token(USER_ID)} ([email])"
        assert second.getMessage() == f"Unexpected error for conversation {_token(CONVERSATION_ID)}"
    finally:
        logger.removeHandler(export_handler)
        logger.removeHandler(console_handler)


def test_records_built_by_log_event_pass_the_filter_unchanged():
    """log_event and debug records are built here already; the filter leaves them alone."""
    scrub = telemetry.IdentifierScrubFilter()
    for message in (telemetry.LOGGER_EVENT_MESSAGE, telemetry.LOGGER_DEBUG_MESSAGE):
        record = logging.LogRecord("x", logging.INFO, __file__, 1, message, None, None)
        record.sc_message = f"[debug] {USER_ID}"
        assert scrub.filter(record) is True
        assert record.msg == message and record.sc_message == f"[debug] {USER_ID}"


DASHLESS_ID = USER_ID.replace("-", "")


@pytest.mark.parametrize("text, expected", [
    (f"user {DASHLESS_ID}", f"user {_token(DASHLESS_ID)}"),
    (f"document {USER_ID[:13]}", f"document {_token(USER_ID[:13])}"),
    (f"run {USER_ID[:8]} failed", f"run {_token(USER_ID[:8])} failed"),
    (f"agent_{DASHLESS_ID}", f"agent_{_token(DASHLESS_ID)}"),
    (f"conversation-{USER_ID}.", f"conversation-{_token(USER_ID)}."),
    ("on 2026-12-12 after 1734000000000 ms and 12345678 rows", "on 2026-12-12 after 1734000000000 ms and 12345678 rows"),
    ("version 1.0.196, words decade and cafe", "version 1.0.196, words decade and cafe"),
    (f"already {_token(USER_ID)}", f"already {_token(USER_ID)}"),
])
def test_one_rule_covers_an_id_however_it_is_written(text, expected):
    """With dashes, without, or cut short; plain numbers, dates and words stay as written."""
    assert telemetry.scrub_identifiers(text) == expected


def _raise_chained():
    try:
        raise KeyError(f"missing partition {DASHLESS_ID}")
    except KeyError as cause:
        raise RuntimeError(f"lookup failed for {USER_ID} ({EMAIL})") from cause


def test_exception_text_and_its_causes_are_cleaned_for_the_exporter():
    """The exception a record carries reaches the exporter cleaned; others see the original."""
    logger = logging.getLogger("test.telemetry.identifier_privacy.exceptions")
    logger.propagate = False
    logger.setLevel(logging.INFO)
    export_handler = _export_handler_class()()
    export_handler.seen = []
    console_handler = _export_handler_class()()
    console_handler.seen = []
    console_handler.__class__.__module__ = "logging"
    logger.addHandler(export_handler)
    logger.addHandler(console_handler)
    try:
        telemetry.attach_identifier_scrub_filter(logger)
        try:
            _raise_chained()
        except RuntimeError:
            logger.exception(telemetry.LOGGER_EVENT_MESSAGE)
            original = sys.exc_info()[1]
        [exported], [console] = export_handler.seen, console_handler.seen
        exc_type, exc_value, exc_traceback = exported.exc_info
        assert exc_type.__name__ == "RuntimeError" and exc_type.__module__ == "builtins"
        assert str(exc_value) == f"lookup failed for {_token(USER_ID)} ([email])"
        # str(KeyError) quotes its message; the cleaned copy keeps that text, scrubbed.
        assert str(exc_value.__cause__) == f"'missing partition {_token(DASHLESS_ID)}'"
        assert exc_traceback is original.__traceback__
        stack = "".join(traceback.format_exception(*exported.exc_info))
        assert USER_ID not in stack and DASHLESS_ID not in stack and EMAIL not in stack
        assert "_raise_chained" in stack
        # The original exception and the record other handlers get are untouched.
        assert console.exc_info[1] is original and USER_ID in str(original)
    finally:
        logger.removeHandler(export_handler)
        logger.removeHandler(console_handler)


def test_log_event_exception_records_are_cleaned_by_the_filter():
    """exceptionTraceback=True records are built by log_event; their exception is still cleaned."""
    try:
        _raise_chained()
    except RuntimeError:
        record = logging.LogRecord(
            "x", logging.ERROR, __file__, 1, telemetry.LOGGER_EVENT_MESSAGE, None, sys.exc_info(),
        )
    replacement = telemetry.IdentifierScrubFilter().filter(record)
    assert isinstance(replacement, logging.LogRecord) and replacement is not record
    assert str(replacement.exc_info[1]) == f"lookup failed for {_token(USER_ID)} ([email])"
    assert USER_ID in str(record.exc_info[1])


@pytest.mark.parametrize("text, expected", [
    ("Contact someone.example@example.com.", "Contact [email]."),
    ("a@b.co and c.d@e.f.gh", "[email] and [email]"),
    ("mail: first.last+tag@sub.example.org;", "mail: [email];"),
    ("x@host.com-x", "[email]-x"),
    ("@example.com", "@example.com"),
    ("user@localhost", "user@localhost"),
    ("a@b..com", "a@b..com"),
])
def test_email_addresses_are_found_from_their_at_sign(text, expected):
    assert telemetry.scrub_identifiers(text) == expected


@pytest.mark.parametrize("payload", [
    "%" * 200000,
    "%" * 100000 + "@" + "a" * 100000,
    "a@" * 100000,
    "x@." + "ab." * 100000 + "1",
    "x@" + "a." * 100000,
], ids=["percent-run", "long-domain", "many-at-signs", "empty-label", "many-labels"])
def test_email_scrub_stays_linear_on_crafted_text(payload):
    """CodeQL py/polynomial-redos: a pattern that starts with the local part is quadratic."""
    started = time.perf_counter()
    telemetry.scrub_identifiers(payload)
    assert time.perf_counter() - started < 1.0


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
