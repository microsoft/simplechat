# test_m365_graph_throttle_retry.py
#!/usr/bin/env python3
"""
Functional test for Microsoft Graph throttling retry on reads.
Version: 1.0.292
Implemented in: 1.0.292

This test ensures that a Microsoft Graph read throttled (429) or unavailable (503) briefly is
waited out and sent again, that a long Retry-After still surfaces as ``throttled``, that writes
and sends are never resent, that a missing Retry-After backs off within the request's budget,
and that every throttled response is logged without content or tokens.
"""

import json
import sys
import types
from pathlib import Path

import pytest

APP_DIR = Path(__file__).resolve().parents[1] / "application" / "single_app"
sys.path.insert(0, str(APP_DIR))

# Test-path setup must precede imports of the actual application modules.
import functions_m365_transport as transport_module  # noqa: E402
from functions_m365_transport import M365CloudConfig, M365ProviderError, M365Transport  # noqa: E402

CLOUD = M365CloudConfig("https://graph.microsoft.com/v1.0", "https://login.microsoftonline.com/tenant-1")
TOKEN = "unit-test-secret-token"


class FakeResponse:
    def __init__(self, payload=None, status=200, *, headers=None, body=None):
        self.status_code = status
        self.body = json.dumps(payload if payload is not None else {}).encode() if body is None else body
        self.headers = {"Content-Type": "application/json", **(headers or {})}
        self.closed = False

    def iter_content(self, chunk_size):
        for index in range(0, len(self.body), chunk_size):
            yield self.body[index:index + chunk_size]

    def close(self):
        self.closed = True


class Harness:
    def __init__(self, monkeypatch, responses, *, source="email"):
        self.responses = list(responses)
        self.calls = []
        self.sleeps = []
        self.progress = 0
        self.logs = []
        context = types.SimpleNamespace(data_user_id="user-1", tenant_id="tenant-1")
        monkeypatch.setattr(transport_module, "get_m365_context", lambda **kwargs: context)
        monkeypatch.setattr(
            transport_module, "authorize_m365_source", lambda *args, **kwargs: (context, None),
        )
        monkeypatch.setattr(
            transport_module, "log_m365_throttled_response", lambda **fields: self.logs.append(fields),
        )
        self.client = M365Transport(
            source, "action-1", cloud=CLOUD, request=self.request,
            token_provider=lambda scopes, ctx: {"access_token": TOKEN}, sleep=self.sleeps.append,
        )

    def request(self, method, url, **kwargs):
        self.calls.append((method, url))
        return self.responses.pop(0)

    def count_progress(self):
        self.progress += 1


def throttled(retry_after=None, *, status=429, scope=None):
    headers = {}
    if retry_after is not None:
        headers["Retry-After"] = str(retry_after)
    if scope is not None:
        headers["x-ms-throttle-scope"] = scope
    return FakeResponse({"error": {"code": "TooManyRequests", "message": "private detail"}}, status=status, headers=headers)


def test_short_retry_after_is_waited_then_the_read_succeeds(monkeypatch):
    first = throttled(3, scope="Tenant_Application/ReadWrite/tenant-guid/app-guid")
    harness = Harness(monkeypatch, [first, FakeResponse({"value": [{"id": "m1"}]})])
    with harness.client.callback_context(None, harness.count_progress):
        result = harness.client.request_json("GET", "/me/messages", ["Mail.Read"])
    assert result == {"value": [{"id": "m1"}]}
    assert len(harness.calls) == 2 and first.closed
    assert sum(harness.sleeps) == 3 and max(harness.sleeps) <= transport_module.M365_THROTTLE_WAIT_SLICE_SECONDS
    # The wait reports progress, so a worker lease or cancellation check never sees a hang.
    assert harness.progress >= 3
    assert len(harness.logs) == 1
    log = harness.logs[0]
    assert log["status_code"] == 429 and log["retried"] is True and log["wait_seconds"] == 3
    assert log["retry_after_seconds"] == 3
    assert log["source"] == "email" and log["attempt"] == 1
    assert log["throttle_scope"] == "tenant_application_readwrite"
    assert TOKEN not in json.dumps(log) and "guid" not in json.dumps(log)


def test_long_retry_after_returns_throttled_unchanged(monkeypatch):
    harness = Harness(monkeypatch, [throttled(41)])
    with pytest.raises(M365ProviderError) as raised:
        harness.client.request_json("GET", "/me/events", ["Calendars.Read"])
    assert raised.value.code == "throttled" and raised.value.retry_after_seconds == 41
    assert len(harness.calls) == 1 and harness.sleeps == []
    assert harness.logs[0]["retried"] is False and harness.logs[0]["wait_seconds"] == 0


@pytest.mark.parametrize("method,path", [
    ("POST", "/me/sendMail"), ("POST", "/me/messages"), ("PATCH", "/me/messages/m1"),
    ("DELETE", "/me/events/e1"), ("POST", "/me/events"),
])
def test_writes_and_sends_are_never_resent(monkeypatch, method, path):
    harness = Harness(monkeypatch, [throttled(1)])
    with pytest.raises(M365ProviderError) as raised:
        harness.client.request_json(method, path, ["Mail.Send"], json_body={"x": 1})
    assert raised.value.code == "throttled"
    assert len(harness.calls) == 1 and harness.sleeps == []
    assert harness.logs[0]["retried"] is False


def test_read_only_search_posts_are_retried(monkeypatch):
    harness = Harness(monkeypatch, [throttled(1), FakeResponse({"value": []})], source="spo")
    result = harness.client.request_json("POST", "/search/query", ["Files.Read.All"], json_body={"requests": []})
    assert result == {"value": []} and len(harness.calls) == 2
    assert transport_module.is_m365_read_request("POST", "https://graph.microsoft.com/v1.0/copilot/retrieval")
    assert not transport_module.is_m365_read_request("POST", "https://graph.microsoft.com/v1.0/me/sendMail")


def test_missing_retry_after_backs_off_within_the_budget(monkeypatch):
    responses = [throttled(status=503) for _ in range(transport_module.M365_THROTTLE_MAX_RETRIES + 1)]
    harness = Harness(monkeypatch, responses)
    with pytest.raises(M365ProviderError) as raised:
        harness.client.request_json("GET", "/me/drive/root/children", ["Files.Read"])
    assert raised.value.code == "service_unavailable"
    assert len(harness.calls) == transport_module.M365_THROTTLE_MAX_RETRIES + 1
    assert 0 < sum(harness.sleeps) <= transport_module.M365_THROTTLE_TOTAL_WAIT_SECONDS
    waits = [log["wait_seconds"] for log in harness.logs if log["retried"]]
    assert len(waits) == transport_module.M365_THROTTLE_MAX_RETRIES
    # Exponential: each wait's ceiling doubles, and none is an immediate retry.
    for index, wait in enumerate(waits):
        ceiling = min(
            transport_module.M365_THROTTLE_BACKOFF_MAX_SECONDS,
            transport_module.M365_THROTTLE_BACKOFF_BASE_SECONDS * 2 ** index,
        )
        assert ceiling / 2 <= wait <= ceiling
    assert harness.logs[-1]["retried"] is False


def test_zero_retry_after_still_waits(monkeypatch):
    harness = Harness(monkeypatch, [throttled(0), FakeResponse({"id": "me"})])
    assert harness.client.request_json("GET", "/me", ["User.Read"]) == {"id": "me"}
    assert sum(harness.sleeps) >= 1


def test_download_retries_a_throttled_graph_read(monkeypatch):
    content = FakeResponse(status=200, headers={"Content-Type": "text/plain"}, body=b"hello")
    harness = Harness(monkeypatch, [throttled(2), content], source="onedrive")
    with harness.client.download_file(
        "drive-1", "item-1", suffix=".txt", allowed_mime_types=["text/plain"], max_bytes=100,
    ) as downloaded:
        assert downloaded.size_bytes == 5
    assert len(harness.calls) == 2 and sum(harness.sleeps) == 2


def test_throttle_log_keeps_codes_and_numbers_only(monkeypatch):
    import functions_appinsights

    captured = []
    monkeypatch.setattr(functions_appinsights, "log_event", lambda message, **kwargs: captured.append((message, kwargs)))
    transport_module.log_m365_throttled_response(
        status_code=429, source="spo", operation="search_files", retried=True, wait_seconds=2.5,
        retry_after_seconds=2, throttle_scope="tenant_application_readwrite", attempt=1,
    )
    message, kwargs = captured[0]
    extra = kwargs["extra"]
    assert extra["resource"] == "spo" and extra["operation"] == "search_files"
    assert extra["status_code"] == 429 and extra["failure_code"] == "throttled"
    assert extra["outcome"] == "retried" and extra["wait_seconds"] == 2.5
    assert extra["reason"] == "tenant_application_readwrite"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
