#!/usr/bin/env python3
# test_planetary_computer_connection.py
"""
Functional test for the Planetary Computer action's connection test.
Version: 1.0.348
Implemented in: 1.0.348

This test ensures that the connection test reports a reachable, refused, unreachable and disallowed
catalog in words a person can act on, reads past the cache, and never repeats an address or a token.
"""

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict

import pytest
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "application" / "single_app"))

import functions_planetary_computer as catalog  # noqa: E402
import planetary_computer_settings as rules  # noqa: E402
from functions_outbound_destinations import OutboundDestinationError  # noqa: E402
from test_support.app_source import run_definitions  # noqa: E402

GEO_HOST = "https://imagery.abc123.eastus.geocatalog.spatio.azure.com"
PUBLIC = {"type": "planetary_computer", "additionalFields": {"catalog_source": "public_catalog"}}
OWNED = {"type": "planetary_computer", "endpoint": GEO_HOST, "additionalFields": {"catalog_source": "geocatalog"}}


class Session:
    def __init__(self, status=200, payload=None, error=None):
        self.reply = SimpleNamespace(
            status_code=status, close=lambda: None,
            iter_content=lambda chunk_size: iter([json.dumps(payload if payload is not None else {}).encode()]),
        )
        self.error = error

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def request(self, *_args, **_kwargs):
        if self.error:
            raise self.error
        return self.reply


@pytest.fixture
def probe(monkeypatch):
    logs = []
    monkeypatch.setattr(catalog, "log_event", lambda *_args, **_kwargs: None)

    def run(manifest, *, token=None, **session):
        def get_token(_scope):
            if token:
                raise token
            return SimpleNamespace(token="synthetic-token", expires_on=9e9)

        def client(value):
            return catalog.CatalogClient(
                value, tokens=catalog.TokenSource(SimpleNamespace(get_token=get_token)),
                cache=catalog.CatalogCache(), session_factory=lambda: Session(**session),
            )

        namespace = {
            **{name: getattr(rules, name) for name in (
                "CATALOG_SOURCE_GEOCATALOG", "PLANETARY_COMPUTER_PLUGIN_TYPE", "get_catalog_source",
            )},
            "CatalogClient": client, "CatalogError": catalog.CatalogError, "Any": Any, "Dict": Dict,
            "_log_connection_test": lambda *args, **_kwargs: logs.append(args),
        }
        run_definitions(
            "functions_action_connection_tests.py",
            {"test_planetary_computer_connection", "build_success_result", "build_failure_result"}, namespace,
        )
        result = namespace["test_planetary_computer_connection"](manifest)
        text = json.dumps([result, logs])
        assert "imagery.abc123" not in text and "evil.example" not in text and "synthetic-token" not in text
        return result

    return run


def test_a_reachable_catalog_reports_how_many_collections_it_has(probe):
    result = probe(PUBLIC, payload={"collections": [{"id": "a"}, {"id": "b"}]})
    assert result["success"] is True and result["message"] == "Read the public catalog: 2 collections."
    assert result["details"] == {"collection_count": 2, "sign_in": "none needed"}
    result = probe(OWNED, payload={"collections": [{"id": "a"}]})
    assert result["message"] == "Read the GeoCatalog with SimpleChat's managed identity: 1 collection."
    assert result["details"]["sign_in"] == "managed identity"


@pytest.mark.parametrize("session,status,error_type,words", [
    ({"status": 403}, 403, "authorization", "GeoCatalog Reader"),
    ({"status": 404}, 404, "not_found", "nothing"),
    ({"payload": {"title": "not a catalog"}}, 400, "invalid_reply", "not with a STAC catalog"),
    ({"error": requests.ConnectionError(f"{GEO_HOST} refused")}, 502, "unreachable", "could not be reached"),
    ({"error": requests.Timeout(f"{GEO_HOST} slow")}, 504, "timeout", "in time"),
    ({"error": OutboundDestinationError("This destination is not permitted.")}, 400, "destination_policy", "not permitted"),
    ({"token": ValueError("synthetic-token")}, 400, "authentication", "managed identity"),
])
def test_a_failed_test_says_what_to_correct(probe, session, status, error_type, words):
    result = probe(OWNED, **session)
    assert result["success"] is False and result["status"] == status
    assert result["details"]["error_type"] == error_type and words in result["error"]


def test_an_address_that_is_not_a_geocatalog_is_never_called(probe):
    result = probe({**OWNED, "endpoint": "https://evil.example"}, error=AssertionError("called"))
    assert result["success"] is False and result["details"]["error_type"] == "configuration"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
