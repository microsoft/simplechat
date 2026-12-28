#!/usr/bin/env python3
# test_azure_maps_lookup_limits.py
"""
Functional test for the limits on Azure Maps location lookups.
Version: 1.0.346
Implemented in: 1.0.346

This test ensures that lookups are counted per person and per conversation in a fixed window, that a
lookup one limit refuses isn't counted against the other, that concurrent lookups are all counted, that
a store failure refuses the lookup, and that the counters never hold an ID.
"""

import sys
import types
from pathlib import Path

import pytest

APP_DIR = Path(__file__).resolve().parents[1] / "application" / "single_app"
sys.path.insert(0, str(APP_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_support.raster_layer_stub import raster_layers_stub  # noqa: E402


@pytest.fixture()
def limits(monkeypatch):
    for name, attributes in {
        "config": {"SECRET_KEY": "test"},
        "functions_appinsights": {"log_event": lambda *args, **kwargs: None},
        "functions_workflow_assist": {"WorkflowAssistError": RuntimeError},
    }.items():
        module = types.ModuleType(name)
        module.__dict__.update(attributes)
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setitem(sys.modules, "functions_raster_layers", raster_layers_stub())
    for name in (
        "functions_azure_maps", "functions_azure_maps_services", "functions_workflow_assist_limits",
        "functions_azure_maps_lookup_limits", "functions_map_layer_access",
    ):
        monkeypatch.delitem(sys.modules, name, raising=False)
    import functions_azure_maps_lookup_limits as module

    yield module
    for name in ("functions_azure_maps", "functions_azure_maps_services", "functions_workflow_assist_limits", "functions_azure_maps_lookup_limits"):
        sys.modules.pop(name, None)


class Store:
    def __init__(self, module, lose_races=0, broken=False):
        self.module, self.lose_races, self.broken, self.documents = module, lose_races, broken, {}

    def read(self, document_id):
        if self.broken:
            raise self.module.AssistLimitStoreError("down")
        return self.documents.get(document_id)

    def _write(self, document):
        if self.lose_races:
            self.lose_races -= 1
            raise self.module.AssistLimitConflict()
        self.documents[document["id"]] = {**document, "_etag": "e"}

    def create(self, document):
        self._write(document)

    def replace(self, document, etag):
        self._write(document)


def _limiter(module, store, clock, *, user=3, conversation=2, window=60):
    return module.LookupLimiter(store, {
        "azure_maps_lookup_limit_per_user": user, "azure_maps_lookup_limit_per_conversation": conversation,
        "azure_maps_lookup_limit_window_seconds": window,
    }, clock=lambda: clock[0])


def _counts(store):
    return sorted(document["count"] for document in store.documents.values())


def test_both_limits_hold_and_the_window_starts_again(limits):
    store, clock = Store(limits), [1000]
    limiter = _limiter(limits, store, clock)
    limiter.count_lookup("person", "one")
    limiter.count_lookup("person", "one")
    with pytest.raises(limits.LocationLookupError) as refused:
        limiter.count_lookup("person", "one")
    assert (refused.value.code, refused.value.retry_after_seconds) == ("lookup_rate_limited", 60)
    assert _counts(store) == [2, 2], "a refused lookup is counted nowhere"
    limiter.count_lookup("person", "two")
    clock[0] = 1030
    with pytest.raises(limits.LocationLookupError) as refused:
        limiter.count_lookup("person", "three")
    assert refused.value.message.startswith("This person") and refused.value.retry_after_seconds == 30
    clock[0] = 1060
    limiter.count_lookup("person", "one")
    assert "person" not in str(store.documents) and "'one'" not in str(store.documents)


def test_races_are_retried_and_failures_refuse_the_lookup(limits):
    store = Store(limits, lose_races=3)
    _limiter(limits, store, [1000]).count_lookup("person", "one")
    assert _counts(store) == [1, 1]
    for broken in (Store(limits, broken=True), Store(limits, lose_races=100)):
        with pytest.raises(limits.LocationLookupError) as refused:
            _limiter(limits, broken, [1000]).count_lookup("person", "one")
        assert refused.value.code == "lookup_limit_unavailable"
    with pytest.raises(limits.LocationLookupError) as refused:
        _limiter(limits, Store(limits), [1000]).count_lookup("", "one")
    assert refused.value.code == "not_signed_in"


def test_saved_limits_are_kept_in_range(limits):
    key = "azure_maps_lookup_limit_window_seconds"
    assert [limits.normalize_lookup_limit(key, value) for value in ("5", 900, "", None, "x", 10 ** 9)] == [60, 900, 600, 600, 600, 86400]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
