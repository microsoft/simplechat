#!/usr/bin/env python3
# test_openapi_success_status_outcomes.py
"""
Functional test for HTTP success statuses and unknown write outcomes of HTTP actions.
Version: 1.0.XXX
Implemented in: 1.0.240

This test ensures that the OpenAPI action reports every 2xx answer as a success (200, 201,
202, 204, an empty body and a write answered in text), keeps redaction, truncation and
citation tracking for each, and still reports 4xx as a failure. It also ensures that a write
whose answer was lost says so and is not sent again by a retried operation step, and that the
Smart HTTP action accepts the same statuses.

The real modules run in a fresh process with the offline bootstrap and mocked HTTP. Imports
of the application are deferred until that bootstrap is active.
"""

import importlib
import json
import logging
from pathlib import Path
import subprocess
import sys
import traceback
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest


ROOT = Path(__file__).resolve().parents[1]
SEND = "semantic_kernel_plugins.openapi_plugin.guarded_request"
URL = "https://example.test/tickets"
SECRET = "synthetic-secret-value"
SPEC = {
    "openapi": "3.0.0", "info": {"title": "Tickets", "version": "1"},
    "paths": {"/tickets": {
        method: {"operationId": name, "responses": {"200": {"description": "OK"}}}
        for method, name in (
            ("get", "listTickets"), ("post", "createTicket"), ("put", "replaceTicket"),
            ("patch", "updateTicket"), ("delete", "deleteTicket"),
        )
    }},
}
WRITES = ("createTicket", "replaceTicket", "updateTicket", "deleteTicket")
MODES = (
    "json_success", "accepted", "empty_body", "text_body", "client_error", "truncation",
    "unknown_outcome", "known_outcome", "journal", "smart_http",
)
LOOP_MODES = ("journal", "smart_http")
RESULT_PREFIX = "OUTCOMES "


def _check(condition, message):
    if not condition:
        raise AssertionError(message)


def _response(status, body=b""):
    import requests

    response = requests.Response()
    response.status_code = status
    response.url = URL
    response._content = body
    return response


def _plugin():
    from semantic_kernel_plugins.openapi_plugin import OpenApiPlugin

    return OpenApiPlugin(base_url="https://example.test", openapi_spec_content=SPEC)


def _call(plugin, logger, name, response):
    """Call one operation; return its result, the logged invocation and the new citations."""
    outcome = {"side_effect": response} if isinstance(response, Exception) else {"return_value": response}
    before = len(plugin.function_calls)
    with patch(SEND, **outcome) as send:
        result = getattr(plugin, name)(title="Printer")
    _check(send.call_count == 1, f"{name} was sent {send.call_count} times")
    return result, logger.invocations[-1], plugin.function_calls[before:]


def _succeeded(result, invocation, citations, label):
    from functions_orchestration_actions import _function_result_outcome

    _check(invocation.success is True and invocation.error_message is None, f"{label} was recorded as a failure")
    _check(_function_result_outcome(result) == "returned", f"an orchestration step would fail on {label}")
    _check(len(citations) == 1, f"{label} was not tracked for citations")


def _json_success(logger):
    plugin = _plugin()
    for status in (200, 201, 203, 207):
        for name in ("listTickets", *WRITES):
            body = {"result": {"number": "T-1", "api_key": SECRET}}
            result, invocation, citations = _call(plugin, logger, name, _response(status, json.dumps(body).encode()))
            _succeeded(result, invocation, citations, f"{name} HTTP {status}")
            _check(result == body, "the API's JSON must be returned as it was sent")
            _check(SECRET not in json.dumps(citations), "a citation kept a secret")


def _accepted(logger):
    plugin = _plugin()
    cases = ((b'{"job": "J-1"}', {"job": "J-1"}), (b"", None), (b"Queued", "Queued"))
    for body, returned in cases:
        result, invocation, citations = _call(plugin, logger, "createTicket", _response(202, body))
        _succeeded(result, invocation, citations, f"HTTP 202 with {body!r}")
        _check(result["status_code"] == 202 and result["status"] == "accepted", "202 must be stated as accepted")
        _check("has not finished" in result["message"], "202 must not read as finished work")
        _check(result.get("response") == returned, "the body of a 202 was lost")


def _empty_body(logger):
    plugin = _plugin()
    for status in (200, 201, 204, 205):
        for body in (b"", b" \r\n", None):
            for name in ("listTickets", "deleteTicket"):
                result, invocation, citations = _call(plugin, logger, name, _response(status, body))
                _succeeded(result, invocation, citations, f"{name} HTTP {status} without a body")
                _check(result["status_code"] == status and result["status"] == "completed", "status missing")
                _check("no content" in result["message"], "an empty body must be stated")


def _text_body(logger):
    plugin = _plugin()
    for name in WRITES:
        response = _response(201, f"Created. token={SECRET}".encode())
        result, invocation, citations = _call(plugin, logger, name, response)
        _succeeded(result, invocation, citations, f"{name} answered in text")
        _check(result["response"].startswith("Created."), "the text of the answer was lost")
        _check(SECRET not in json.dumps(result) + json.dumps(citations), "the text was not redacted")
    result, _invocation, _citations = _call(plugin, logger, "createTicket", _response(201, b"x" * 150000))
    _check(len(result["response"]) == 100000 and result["truncated"] is True, "long text was not shortened")
    # A read that answers in text stays a failure, as before: nothing was changed by it.
    result, invocation, _citations = _call(plugin, logger, "listTickets", _response(200, b"not JSON"))
    _check(result["error"] == "JSON parse error" and invocation.success is False, "the read rule changed")


def _client_error(logger):
    plugin = _plugin()
    for status in (400, 401, 403, 404, 409, 422, 429):
        for name in ("listTickets", "createTicket"):
            body = f"refused password={SECRET}".encode()
            result, invocation, citations = _call(plugin, logger, name, _response(status, body))
            if status == 404 and name == "listTickets":
                # From 1.0.XXX a read answered "not found" is the service's answer, typed as a
                # result that is not an error (test_not_found_result_all_routes.py).
                _check(invocation.success is True and invocation.error_message is None, "a read found nothing")
                _check(result["outcome"] == "not_found" and "error" not in result, "a read found nothing")
                _check(SECRET not in json.dumps(result), "not-found redaction changed")
                continue
            _check(invocation.success is False and invocation.error_message == f"HTTP {status}", "4xx must fail")
            _check(result["error"] == f"HTTP {status}" and result["status_code"] == status, "4xx result changed")
            _check(result["error_type"] == "http_status", "a refused request has a known outcome")
            _check(SECRET not in json.dumps(result) and not citations, "4xx redaction or tracking changed")


def _truncation(logger):
    plugin = _plugin()
    rows = [{"text": "y" * 5000} for _ in range(30)]
    for status in (200, 201):
        result, invocation, citations = _call(plugin, logger, "createTicket", _response(status, json.dumps(rows).encode()))
        _succeeded(result, invocation, citations, f"large HTTP {status}")
        _check(result["showing_first"] == 10 and len(result["data"]) == 10, f"HTTP {status} was not shortened")
    result, _invocation, _citations = _call(plugin, logger, "createTicket", _response(202, json.dumps(rows).encode()))
    _check(result["response"]["original_count"] == 30, "HTTP 202 was not shortened")


def _unknown_outcome(logger):
    import requests

    plugin = _plugin()
    lost = (
        requests.exceptions.ReadTimeout("lost"), requests.exceptions.ConnectionError("reset"),
        requests.exceptions.ChunkedEncodingError("cut"), _response(502, b"gateway"), _response(504, b"gateway"),
    )
    for answer in lost:
        for name in WRITES:
            result, invocation, _citations = _call(plugin, logger, name, answer)
            _check(invocation.success is False and result["error"], "a lost answer is not a success")
            _check(result["error_type"] == "outcome_unknown", f"{answer!r} must be reported as unknown")
            _check("Do not repeat it" in result["message"], "the model must be told not to repeat the write")
        result, _invocation, _citations = _call(plugin, logger, "listTickets", answer)
        _check(result["error_type"] in ("http_status", "request_failed"), "a read has no outcome to lose")


def _known_outcome(logger):
    import requests
    from urllib3.exceptions import MaxRetryError, NewConnectionError

    plugin = _plugin()
    refused = requests.exceptions.ConnectionError(MaxRetryError(None, URL, NewConnectionError(None, "refused")))
    for answer in (requests.exceptions.ConnectTimeout("no connection"), refused, _response(500, b"failed")):
        result, invocation, _citations = _call(plugin, logger, "createTicket", answer)
        _check(invocation.success is False, f"{answer!r} is not a success")
        _check(result["error_type"] in ("http_status", "request_failed"), f"{answer!r} must not be reported as unknown")


def _journal(_logger, loop):
    """A retried operation step sends neither a write that succeeded nor one whose answer was lost."""
    import requests
    from semantic_kernel import Kernel
    from semantic_kernel.filters import FilterTypes
    from semantic_kernel.functions import KernelArguments
    from functions_orchestration_operations import OperationJournal, OperationRecoveryError, operation_journal_scope
    from test_support.m365 import CosmosContainer

    def attempt(store, answer):
        """One attempt of the same step, with its own journal object over the saved receipts."""
        journal = OperationJournal(
            store, "root-run", "open-ticket", "user-1", "conversation-1",
            fingerprint="a" * 64, authorize=lambda: None,
        )
        kernel = Kernel()
        kernel.add_plugin(_plugin().get_kernel_plugin("tickets"))
        kernel.add_filter(FilterTypes.FUNCTION_INVOCATION, journal.function_filter)
        outcome = {"side_effect": answer} if isinstance(answer, Exception) else {"return_value": answer}
        with patch(SEND, **outcome) as send, operation_journal_scope(journal):
            try:
                value = loop.run_until_complete(kernel.invoke(
                    plugin_name="tickets", function_name="createTicket",
                    arguments=KernelArguments(kwargs={"title": "Printer"}),
                )).value
            except Exception:
                value = None
        return send.call_count, value, journal.failure

    store = CosmosContainer("run_id")
    sent, value, failure = attempt(store, _response(201, b'{"number": "T-1"}'))
    _check((sent, value, failure) == (1, {"number": "T-1"}, None), "a created ticket must complete its step")
    sent, value, failure = attempt(store, _response(201, b'{"number": "T-2"}'))
    _check((sent, value, failure) == (0, {"number": "T-1"}, None), "a retry must use the saved result")

    for answer in (requests.exceptions.ReadTimeout("lost"), _response(504, b"gateway")):
        store = CosmosContainer("run_id")
        sent, value, failure = attempt(store, answer)
        _check(sent == 1 and isinstance(failure, OperationRecoveryError), "a lost answer must end the step")
        receipt = next(iter(store.items.values()))
        _check([call["state"] for call in receipt["calls"].values()] == ["started"], "the lost call was saved as done")
        sent, value, failure = attempt(store, _response(201, b'{"number": "T-2"}'))
        _check(sent == 0 and isinstance(failure, OperationRecoveryError), "a retry repeated an uncertain write")


class _Stream:
    """One answer of an aiohttp session."""

    def __init__(self, status, body):
        self.status, self.reason, self.headers = status, "synthetic", {"content-type": "text/plain"}
        self.content = SimpleNamespace(iter_chunked=lambda _size: self._chunks(body))

    @staticmethod
    async def _chunks(body):
        if body:
            yield body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False


def _smart_http(_logger, loop):
    module = importlib.import_module("semantic_kernel_plugins.smart_http_plugin")
    plugin = module.SmartHttpPlugin()

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        def get(self, *_args, **_kwargs):
            return answer

        post = get

    def both():
        with patch.object(module, "create_guarded_aiohttp_session", return_value=Session()), \
                patch.object(module, "normalize_outbound_url", return_value=SimpleNamespace(url=URL)):
            return (
                loop.run_until_complete(plugin.get_web_content_async(URL)),
                loop.run_until_complete(plugin.post_web_content_async(URL, "{}")),
            )

    for status in (200, 201, 203):
        answer = _Stream(status, b"Saved")
        _check(both() == ("Saved", "Saved"), f"HTTP {status} must return its content")
    answer = _Stream(204, b"")
    for result in both():
        _check(result == "HTTP 204: the request succeeded and returned no content.", f"204 result: {result}")
    answer = _Stream(202, b"Queued")
    _check("has not finished" in both()[1] and both()[1].endswith("Queued"), "202 must say it is not finished")
    answer = _Stream(404, b"missing")
    for result in both():
        _check(result.startswith("Error: HTTP 404"), "4xx must stay an error")


def _probe():
    """Run every check in this process and print one JSON line of failures by mode."""
    sys.path.insert(0, str(ROOT / "functional_tests"))
    sys.path.insert(0, str(ROOT / "application" / "single_app"))
    from test_support.offline_bootstrap import offline_app_imports

    failures = {}
    with offline_app_imports() as offline:
        module = importlib.import_module("semantic_kernel_plugins.plugin_invocation_logger")
        for mode in MODES:
            logger = module.PluginInvocationLogger()
            logger.logger = Mock(spec=logging.Logger)
            with patch.object(module, "_plugin_logger", logger), \
                    patch.object(module, "get_current_user_id", return_value="outcome-user"), \
                    patch.object(module, "log_event"):
                check = globals()[f"_{mode}"]
                try:
                    check(logger, offline.loop) if mode in LOOP_MODES else check(logger)
                except Exception:
                    failures[mode] = traceback.format_exc()[-3000:]
    print(f"{RESULT_PREFIX}{json.dumps(failures)}")


@pytest.fixture(scope="module")
def failures():
    completed = subprocess.run(
        [sys.executable, "-B", str(Path(__file__).resolve()), "--probe"],
        cwd=ROOT, text=True, encoding="utf-8", errors="replace", capture_output=True, timeout=300,
    )
    lines = [line for line in completed.stdout.splitlines() if line.startswith(RESULT_PREFIX)]
    if completed.returncode or not lines:
        raise AssertionError(f"The probe did not finish:\n{completed.stderr[-4000:]}")
    return json.loads(lines[-1][len(RESULT_PREFIX):])


@pytest.mark.parametrize("mode", MODES)
def test_http_action_outcomes(failures, mode):
    if mode in failures:
        raise AssertionError(failures[mode])


if __name__ == "__main__":
    if sys.argv[1:] == ["--probe"]:
        _probe()
    else:
        raise SystemExit(pytest.main([__file__, "-q"]))
