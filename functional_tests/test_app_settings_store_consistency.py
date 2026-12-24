# test_app_settings_store_consistency.py
"""
Regression tests for shared settings and conditional writes.
Version: 1.0.233
Implemented in: 0.261.025
1.0.233: the copied update_settings reaches its hooks through platform_hook.
Multi-endpoint new-instance default coverage added in: 0.261.043
Disabled Terms of Use persistence regression: 0.261.050 (#1615)
Retired orchestration settings normalizer loaded in: 0.261.139
Cosmos SDK point-response coverage updated in: 0.261.483

Independent store objects represent workers. Fake services exercise ETag conflicts,
interrupted publication and lease expiry without network access or wall-clock sleeps.
"""

import ast
import copy
from contextlib import contextmanager, nullcontext
import importlib.util
import json
import logging
from pathlib import Path
import socket
import secrets
import sys
from types import SimpleNamespace

import pytest
from azure.core import MatchConditions
from azure.cosmos.exceptions import (
    CosmosAccessConditionFailedError,
    CosmosResourceExistsError,
    CosmosResourceNotFoundError,
)
from azure.cosmos._cosmos_responses import CosmosDict
from redis.exceptions import ConnectionError as RedisConnectionError
from test_support.versioning import assert_app_version_at_least


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

from platform_hooks import platform_hook
from functions_terms_of_use_config import (
    TERMS_OF_USE_REVISION_KEY,
    get_terms_of_use_config,
    normalize_terms_of_use_revision,
)
SPEC = importlib.util.spec_from_file_location("settings_store_under_test", APP / "app_settings_store.py")
store_module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(store_module)
AppSettingsStore = store_module.AppSettingsStore
SettingsConflictError = store_module.SettingsConflictError
SettingsUnavailableError = store_module.SettingsUnavailableError


class FakeRedis:
    def __init__(self):
        self.raw = None
        self.failed = False
        self.fail_publication = False
        self.reads = 0

    def get(self, key):
        assert key == store_module.SETTINGS_STATE_KEY
        self.reads += 1
        if self.failed:
            raise RedisConnectionError("offline")
        return self.raw

    def eval(self, script, key_count, key, previous, replacement):
        assert script == store_module.COMPARE_AND_SET
        assert key_count == 1 and key == store_module.SETTINGS_STATE_KEY
        if self.failed or (self.fail_publication and json.loads(replacement)["state"] == "ready"):
            raise RedisConnectionError("offline")
        previous = previous.decode() if isinstance(previous, bytes) else previous
        if (self.raw.decode() if self.raw else "") != previous:
            return 0
        self.raw = replacement.encode()
        return 1


class FakeCosmos:
    def __init__(self):
        self.etag = 1
        self.document = {"id": "app_settings", "_etag": "1", "enabled": False}
        self.before_replace = None
        self.after_replace = None
        self.before_create = None
        self.failed = False
        self.writes = 0
        self.tokens = []

    def _response(self, response_hook=None):
        document = CosmosDict(copy.deepcopy(self.document), response_headers={})
        if response_hook:
            response_hook({"x-ms-session-token": f"token-{self.etag}"}, document)
        return document

    def read_item(self, item, partition_key, *, response_hook=None, session_token=None):
        assert item == partition_key == "app_settings"
        self.tokens.append(session_token)
        if self.failed:
            raise RuntimeError("Cosmos offline")
        if self.document is None:
            raise CosmosResourceNotFoundError(status_code=404, message="Missing")
        return self._response(response_hook)

    def replace_item(self, item, body, *, etag, match_condition, response_hook=None, session_token=None):
        assert match_condition == MatchConditions.IfNotModified
        callback, self.before_replace = self.before_replace, None
        if callback:
            callback()
        if self.document["_etag"] != etag:
            raise CosmosAccessConditionFailedError(status_code=412, message="Conflict")
        self.etag += 1
        self.writes += 1
        self.document = {**copy.deepcopy(body), "_etag": str(self.etag)}
        result = self._response(response_hook)
        callback, self.after_replace = self.after_replace, None
        if callback:
            callback()
        return result

    def create_item(self, body, *, response_hook=None):
        callback, self.before_create = self.before_create, None
        if callback:
            callback()
        if self.document is not None:
            raise CosmosResourceExistsError(status_code=409, message="Exists")
        self.document = {**copy.deepcopy(body), "_etag": str(self.etag)}
        self.writes += 1
        return self._response(response_hook)


@pytest.fixture
def world(monkeypatch):
    def deny_network(*_args, **_kwargs):
        raise AssertionError("Tests must not contact external services")

    monkeypatch.setattr(socket.socket, "connect", deny_network)
    now = [1000.0]
    monkeypatch.setattr(store_module.time, "time", lambda: now[0])
    cosmos, redis = FakeCosmos(), FakeRedis()
    fallback = []
    workers = [
        AppSettingsStore(cosmos, redis, redis_required=True, on_fallback=fallback.append)
        for _ in range(3)
    ]
    return SimpleNamespace(cosmos=cosmos, redis=redis, a=workers[0], b=workers[1],
                           c=workers[2], now=now, fallback=fallback)


def change(**updates):
    return lambda document: {**document, **updates}


def test_every_worker_reads_shared_state_after_completed_save(world):
    initial_a = world.a.read()
    initial_b = world.b.read()
    assert not initial_a["enabled"]
    assert not initial_b["enabled"]
    stored = world.a.write(change(enabled=True))
    for worker in (world.b, world.a, world.c, world.b):
        observed = worker.read()
        assert observed["enabled"]
        assert observed["_etag"] == stored["_etag"]


def test_no_redis_mode_has_no_worker_snapshot(world):
    a, b = AppSettingsStore(world.cosmos), AppSettingsStore(world.cosmos)
    before = b.read()
    assert not before["enabled"]
    a.write(change(enabled=True))
    after = b.read()
    assert after["enabled"]


@pytest.mark.parametrize("initial_enabled", [False, True])
@pytest.mark.parametrize("shared_cache", [False, True])
def test_disabled_terms_edits_survive_save_and_other_worker_reload(world, initial_enabled, shared_cache):
    writer = world.a if shared_cache else AppSettingsStore(world.cosmos)
    reader = world.b if shared_cache else AppSettingsStore(world.cosmos)
    writer.write(change(enable_terms_of_use=initial_enabled, terms_of_use_message="Original terms"))
    original = reader.read()
    edits = {
        "enable_terms_of_use": False,
        "terms_of_use_title": "Revised title",
        "terms_of_use_message": "Updated **terms** while disabled.",
        "terms_of_use_frequency": "daily",
        "terms_of_use_decline_redirect_url": "/goodbye",
        "terms_of_use_accept_button_text": "Agree",
        "terms_of_use_decline_button_text": "Decline",
    }
    saved = writer.write(change(**edits), expected_etag=original["_etag"])
    for observed in (reader.read(), writer.read(), reader.read(use_cosmos=True)):
        assert {key: observed[key] for key in edits} == edits
        assert observed["_etag"] == saved["_etag"]


def test_returned_settings_do_not_mutate_shared_document(world):
    settings = world.a.read()
    settings["enabled"] = "unsaved"
    observed = world.b.read()
    assert observed["enabled"] is False


def test_partial_writes_merge_authoritative_document_on_conflict(world):
    store = AppSettingsStore(world.cosmos)
    world.cosmos.before_replace = lambda: store.write(change(enabled=True))
    stored = store.write(change(last_update_check_time="new"))
    assert stored["enabled"]
    assert stored["last_update_check_time"] == "new"
    assert world.cosmos.writes == 2


def test_stale_form_is_rejected_without_poisoning_cache(world):
    stale = world.a.read()
    world.b.write(change(enabled=True))
    before = world.redis.raw
    with pytest.raises(SettingsConflictError):
        world.a.write(change(enabled=False), expected_etag=stale["_etag"])
    assert world.redis.raw == before
    observed = world.b.read()
    assert observed["enabled"]


def test_unavailable_redis_rejects_save_before_cosmos_write(world):
    world.a.read()
    before = copy.deepcopy(world.cosmos.document)
    world.redis.failed = True
    with pytest.raises(SettingsUnavailableError):
        world.a.write(change(enabled=True))
    assert world.cosmos.document == before
    observed = world.b.read()
    assert observed == before
    assert world.fallback


def test_client_construction_failure_does_not_enable_cosmos_only_writes(world):
    store = AppSettingsStore(world.cosmos, redis_required=True)
    with pytest.raises(SettingsUnavailableError):
        store.write(change(enabled=True))
    observed = store.read()
    assert observed["enabled"] is False
    assert world.cosmos.writes == 0


def test_interrupted_publication_never_restores_previous_payload(world):
    world.a.read()
    world.redis.fail_publication = True
    with pytest.raises(SettingsUnavailableError):
        world.a.write(change(enabled=True))
    assert json.loads(world.redis.raw)["state"] == "pending"
    observed = world.b.read()
    assert observed["enabled"]
    world.redis.fail_publication = False
    world.now[0] += store_module.WRITE_LEASE_SECONDS + 1
    recovered = world.c.read()
    assert recovered["enabled"]
    assert json.loads(world.redis.raw)["state"] == "ready"


def test_expired_writer_cannot_commit_over_recovery_and_new_save(world):
    world.a.read()

    def take_over():
        world.now[0] += store_module.WRITE_LEASE_SECONDS + 1
        world.b.read()
        world.b.write(change(enabled=True))

    world.cosmos.before_replace = take_over
    with pytest.raises(SettingsConflictError):
        world.a.write(change(enabled=False))
    observed = world.c.read()
    assert observed["enabled"]


def test_delayed_publication_cannot_replace_newer_ready_state(world):
    world.a.read()

    def newer_save():
        world.now[0] += store_module.WRITE_LEASE_SECONDS + 1
        world.b.read()
        world.b.write(change(enabled=True))

    world.cosmos.after_replace = newer_save
    with pytest.raises(SettingsUnavailableError):
        world.a.write(change(enabled=False))
    observed = world.c.read()
    assert observed["enabled"]


def test_migration_retries_against_newer_document(world):
    store = AppSettingsStore(world.cosmos)
    world.cosmos.before_replace = lambda: store.write(change(enabled=True))

    def migrate(current):
        current.setdefault("new_default", "default")
        return current

    migrated = store.write(migrate)
    assert migrated["enabled"]
    assert world.cosmos.document["new_default"] == "default"


def test_session_token_travels_with_shared_payload(world):
    world.a.read()
    state = json.loads(world.redis.raw)
    world.b.read(use_cosmos=True)
    assert world.cosmos.tokens[-1] == state["session_token"]
    world.b.write(change(enabled=True))
    assert state["session_token"] in world.cosmos.tokens


def test_cosmos_failure_cannot_return_old_worker_data(world):
    world.a.read()
    world.redis.failed = True
    world.cosmos.failed = True
    with pytest.raises(RuntimeError, match="Cosmos offline"):
        world.b.read()


def test_creation_and_creation_race_preserve_winner(world):
    world.cosmos.document = None
    store = AppSettingsStore(world.cosmos)
    world.cosmos.before_create = lambda: AppSettingsStore(world.cosmos).write(
        lambda current: current,
        defaults={"id": "app_settings", "enabled": True},
    )
    result = store.write(lambda current: current, defaults={"id": "app_settings", "enabled": False})
    assert result["enabled"]


def load_update_settings(store):
    tree = ast.parse((APP / "functions_settings.py").read_text(encoding="utf-8-sig"))
    names = {
        "update_settings", "coerce_multi_model_endpoint_enablement",
        "validate_content_screening_settings", "normalize_retired_orchestration_settings",
    }
    retired_constants = {"RETIRED_SETTING_KEYS"}
    namespace = {
        "copy": copy, "logging": logging,
        "contextmanager": contextmanager,
        "ScreeningError": type("ScreeningError", (Exception,), {}),
        "ScreeningUnavailableError": type("ScreeningUnavailableError", (Exception,), {}),
        "CONTENT_SCREENING_AVAILABLE": False,
        "COSMOS_METADATA_FIELDS": store_module.COSMOS_METADATA_FIELDS,
        "SETTINGS_REVISION_FIELD": store_module.SETTINGS_REVISION_FIELD,
        "TERMS_OF_USE_REVISION_KEY": TERMS_OF_USE_REVISION_KEY,
        "normalize_terms_of_use_revision": normalize_terms_of_use_revision,
        "_get_app_settings_store": lambda: store,
        "log_event": lambda *_args, **_kwargs: None,
        "is_tabular_processing_enabled": lambda _settings: False,
        "platform_hook": platform_hook,
    }
    for name in (
        "normalize_group_workflow_assignment_settings", "normalize_agents_page_promoted_popular_settings",
        "normalize_document_access_index_required_settings", "normalize_inbound_mcp_settings",
        "normalize_public_workspace_display_settings", "normalize_key_vault_reminder_settings",
        "normalize_model_endpoint_identity_header_settings", "normalize_mixed_source_derived_settings",
    ):
        namespace[name] = lambda settings: None
    nodes = [
        node for node in tree.body
        if (isinstance(node, ast.FunctionDef) and node.name in names)
        or (
            isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id in retired_constants for target in node.targets)
        )
    ]
    connection_tree = ast.parse((APP / "functions_ai_connections.py").read_text(encoding="utf-8-sig"))
    connection_contract = [
        node for node in connection_tree.body
        if (isinstance(node, ast.ClassDef) and node.name == "AIConnectionError")
        or (
            isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "EMBEDDING_SELECTION_KEY" for target in node.targets)
        )
    ]
    exec(compile(ast.Module(body=connection_contract, type_ignores=[]), "functions_ai_connections.py", "exec"), namespace)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "functions_settings.py", "exec"), namespace)
    return namespace["update_settings"]


def test_real_update_settings_rejects_old_full_snapshot_and_merges_deltas(world, monkeypatch):
    monkeypatch.setitem(sys.modules, "functions_embedding_compatibility", SimpleNamespace(
        embedding_settings_write_guard=lambda *_args, **_kwargs: nullcontext(),
    ))
    old = world.a.read()
    update_a, update_b = load_update_settings(world.a), load_update_settings(world.b)
    saved_a = update_a({"enabled": True})
    saved_b = update_b({"last_update_check_time": "new"})
    observed = world.c.read()
    assert saved_a
    assert saved_b
    assert observed["enabled"]
    old["last_update_check_time"] = "stale"
    stale_saved = update_b(old)
    observed = world.c.read()
    assert stale_saved is False
    assert observed["enabled"]


def test_terms_revision_baseline_is_published_once_without_enabling_terms(world):
    world.cosmos.document.update(terms_of_use_message="Existing terms", enable_terms_of_use=False)
    getter = load_get_settings(world.a)
    settings = getter()
    config = get_terms_of_use_config(settings)
    observed = world.b.read()
    assert config["version"] == 1
    assert settings["enable_terms_of_use"] is False
    assert observed[TERMS_OF_USE_REVISION_KEY] == settings[TERMS_OF_USE_REVISION_KEY]
    writes = world.cosmos.writes
    reloaded = getter()
    assert reloaded == settings
    assert world.cosmos.writes == writes


def test_first_terms_message_starts_at_v1_and_metadata_is_server_owned(world):
    initial = load_get_settings(world.a)()
    assert TERMS_OF_USE_REVISION_KEY not in initial
    update = load_update_settings(world.a)
    saved = update({
        "terms_of_use_message": "First terms",
        TERMS_OF_USE_REVISION_KEY: {"version": 999, "hash": "a" * 64},
    })
    config = get_terms_of_use_config(world.b.read())
    assert saved
    assert config["version"] == 1
    saved = update({TERMS_OF_USE_REVISION_KEY: {"version": 0}})
    config = get_terms_of_use_config(world.b.read())
    assert saved
    assert config["version"] == 1


@pytest.mark.parametrize("field,value", [
    ("terms_of_use_title", "New title"),
    ("terms_of_use_message", "Changed text"),
    ("terms_of_use_frequency", "daily"),
])
def test_saved_revision_advances_only_for_changed_terms_including_when_disabled(world, field, value):
    original = {
        "enable_terms_of_use": False, "terms_of_use_title": "Title",
        "terms_of_use_message": "Original terms", "terms_of_use_frequency": "once",
    }
    update = load_update_settings(world.a)
    saved = update(original)
    config = get_terms_of_use_config(world.b.read())
    assert saved
    assert config["version"] == 1
    saved = update({field: value})
    revised = world.b.read()
    config = get_terms_of_use_config(revised)
    assert saved
    assert config["version"] == 2
    assert revised["enable_terms_of_use"] is False
    saved = update({field: value})
    config = get_terms_of_use_config(world.b.read())
    assert saved
    assert config["version"] == 2
    saved = update({field: original[field]})
    config = get_terms_of_use_config(world.b.read())
    assert saved
    assert config["version"] == 3


def test_unrelated_changes_toggles_and_normalized_equivalents_keep_revision(world):
    update = load_update_settings(world.a)
    saved = update({"terms_of_use_title": "Title", "terms_of_use_message": "Line 1\nLine 2"})
    assert saved
    saved = update({
        "app_title": "Other setting", "enable_terms_of_use": True,
        "terms_of_use_title": " Title ", "terms_of_use_message": " Line 1\r\nLine 2 ",
        "terms_of_use_frequency": "one-time",
        "terms_of_use_accept_button_text": "Agree",
        "terms_of_use_decline_redirect_url": "/goodbye",
    })
    config = get_terms_of_use_config(world.b.read())
    assert saved
    assert config["version"] == 1
    saved = update({"enable_terms_of_use": False})
    config = get_terms_of_use_config(world.b.read())
    assert saved
    assert config["version"] == 1
    saved = update({"terms_of_use_message": ""})
    config = get_terms_of_use_config(world.b.read())
    assert saved
    assert config["version"] == 2


@pytest.mark.parametrize("competing_message,expected_version", [("Same edit", 2), ("Other edit", 3)])
def test_revision_is_assigned_against_authoritative_state_on_write_retry(world, competing_message, expected_version):
    update_a = load_update_settings(AppSettingsStore(world.cosmos))
    update_b = load_update_settings(AppSettingsStore(world.cosmos))
    saved = update_a({"terms_of_use_message": "Original"})
    assert saved

    def competing_writer():
        saved = update_b({"terms_of_use_message": competing_message})
        assert saved

    world.cosmos.before_replace = competing_writer
    saved = update_a({"terms_of_use_message": "Same edit"})
    config = get_terms_of_use_config(world.cosmos.document)
    assert saved
    assert config["version"] == expected_version
    assert config["hash"] == world.cosmos.document[TERMS_OF_USE_REVISION_KEY]["hash"]


def test_stale_terms_form_cannot_advance_the_counter(world):
    update = load_update_settings(world.a)
    saved = update({"terms_of_use_message": "Original"})
    assert saved
    stale = world.b.read()
    saved = update({"terms_of_use_message": "New"})
    assert saved
    saved = update({"terms_of_use_message": "Stale"}, expected_etag=stale["_etag"])
    assert saved is False
    config = get_terms_of_use_config(world.c.read())
    assert config["version"] == 2
    assert config["message"] == "New"


def test_unpublished_baseline_during_redis_outage_is_not_reported_as_v1(world):
    world.cosmos.document["terms_of_use_message"] = "Existing legacy terms"
    world.redis.failed = True
    settings = load_get_settings(world.a)()
    assert settings is not None
    assert TERMS_OF_USE_REVISION_KEY not in world.cosmos.document
    config = get_terms_of_use_config(settings)
    assert config["version"] is None


def test_invalid_persisted_revision_is_not_silently_reset(world):
    world.cosmos.document[TERMS_OF_USE_REVISION_KEY] = {"version": True, "hash": "a" * 64}
    before = copy.deepcopy(world.cosmos.document)
    saved = load_update_settings(world.a)({"terms_of_use_message": "New"})
    assert saved is False
    assert world.cosmos.document == before
    assert world.cosmos.writes == 0


def test_startup_does_not_publish_bootstrap_snapshot():
    for filename in ("app.py", "simplechat_scheduler.py"):
        source = (APP / filename).read_text(encoding="utf-8-sig")
        assert "app_settings_cache.update_settings_cache(settings)" not in source


def load_get_settings(store):
    """Use the real getter/default-merge flow, isolating unrelated feature normalizers."""
    tree = ast.parse((APP / "functions_settings.py").read_text(encoding="utf-8-sig"))
    definitions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
    getter = definitions["get_settings"]
    namespace = {
        "copy": copy, "logging": logging, "secrets": secrets,
        "_get_app_settings_store": lambda: store,
        "CosmosResourceNotFoundError": CosmosResourceNotFoundError,
        "SettingsConflictError": SettingsConflictError,
        "SettingsUnavailableError": SettingsUnavailableError,
        "log_event": lambda *_args, **_kwargs: None,
        "_apply_tabular_parity_env_kill_switch": lambda settings: settings,
        "_apply_mixed_source_env_kill_switch": lambda settings: settings,
        "attach_public_workspace_label_context": lambda settings: settings,
        "normalize_document_intelligence_pdf_image_extraction_mode": lambda mode: mode,
        "is_tabular_processing_enabled": lambda settings: False,
        "normalize_terms_of_use_revision": normalize_terms_of_use_revision,
    }
    for node in ast.walk(getter.body[0]):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id not in namespace:
            if node.id.startswith("get_default_"):
                namespace[node.id] = lambda: {}
            elif node.id in {"INBOUND_MCP_SETTINGS_DEFAULTS", "UPLOAD_CATEGORY_LIMIT_DEFAULTS", "LARGE_UPLOAD_LIMITS"}:
                namespace[node.id] = {}
            else:
                namespace[node.id] = 1 if "MAX" in node.id or "MIN" in node.id or "SIZE" in node.id or "PAGES" in node.id else ""
    normalizer = next(node for node in getter.body if isinstance(node, ast.FunctionDef) and node.name == "normalize_loaded_settings")
    for node in ast.walk(normalizer):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            name = node.func.id
            if name.startswith(("normalize_", "apply_custom_")) and name not in namespace:
                namespace[name] = lambda settings: False
    nodes = [getter, definitions["deep_merge_dicts"]]
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "functions_settings.py", "exec"), namespace)
    return namespace["get_settings"]


def test_real_get_settings_migrations_are_stable_after_publication(world):
    getter = load_get_settings(world.a)
    first = getter()
    assert first is not None
    writes = world.cosmos.writes
    second = getter()
    assert second == first
    assert world.cosmos.writes == writes


def test_real_get_settings_migration_does_not_revert_an_admin_write(world):
    world.a.read()
    getter = load_get_settings(world.a)

    def concurrent_writer():
        AppSettingsStore(world.cosmos).write(change(enabled=True))

    world.cosmos.before_replace = concurrent_writer
    result = getter()
    assert result is not None and result["enabled"]
    assert world.cosmos.document["enabled"]


def test_real_get_settings_defers_migration_during_redis_outage(world):
    world.redis.failed = True
    before = copy.deepcopy(world.cosmos.document)
    result = load_get_settings(world.a)()
    assert result is not None
    assert world.cosmos.document == before


def test_real_get_settings_creates_defaults_without_overwriting_winner(world):
    world.cosmos.document = None
    getter = load_get_settings(AppSettingsStore(world.cosmos))
    created = getter()
    assert created is not None
    assert world.cosmos.document["id"] == "app_settings"


def test_new_instance_defaults_multi_endpoint_management_to_enabled(world):
    world.cosmos.document = None
    created = load_get_settings(AppSettingsStore(world.cosmos))()
    assert created is not None
    assert created["enable_multi_model_endpoints"] is True
    assert world.cosmos.document["enable_multi_model_endpoints"] is True


def test_existing_instance_missing_multi_endpoint_setting_stays_disabled(world):
    existing_settings = load_get_settings(world.a)()
    assert existing_settings is not None
    assert existing_settings["enable_multi_model_endpoints"] is False
    assert world.cosmos.document["enable_multi_model_endpoints"] is False


def test_existing_multi_endpoint_opt_out_is_preserved(world):
    world.cosmos.document["enable_multi_model_endpoints"] = False
    existing_settings = load_get_settings(world.a)()
    assert existing_settings is not None
    assert existing_settings["enable_multi_model_endpoints"] is False
    assert world.cosmos.document["enable_multi_model_endpoints"] is False


def test_multi_endpoint_new_instance_default_version():
    assert_app_version_at_least("0.261.043")


def test_missing_shared_document_can_be_initialized_without_an_abandoned_marker(world):
    world.cosmos.document = None
    getter = load_get_settings(world.a)
    created = getter()
    assert created is not None
    assert json.loads(world.redis.raw)["state"] == "ready"


def test_logging_guard_handles_recursive_cache_failure():
    tree = ast.parse((APP / "functions_appinsights.py").read_text(encoding="utf-8-sig"))
    definition = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "_load_logging_settings")
    namespace = {
        "_logging_settings_load_state": SimpleNamespace(),
        "Dict": dict,
        "Any": object,
    }
    calls = []

    def recursive_cache_read():
        calls.append(1)
        recursive_result = namespace["_load_logging_settings"]()
        assert recursive_result == {}
        raise RedisConnectionError("offline")

    namespace["app_settings_cache"] = SimpleNamespace(get_settings_cache=recursive_cache_read)
    exec(compile(ast.Module(body=[definition], type_ignores=[]), "functions_appinsights.py", "exec"), namespace)
    result = namespace["_load_logging_settings"]()
    assert result == {}
    assert calls == [1]
    assert namespace["_logging_settings_load_state"].active is False


def load_cache_module(world, monkeypatch):
    monkeypatch.syspath_prepend(str(APP))
    spec = importlib.util.spec_from_file_location("cache_wiring_under_test", APP / "app_settings_cache.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def cache_dependencies(cache, world, factory=None):
    return cache.AppCacheDependencies(
        settings_container=world.cosmos,
        governance_container=world.cosmos,
        create_redis_client=factory or (lambda **_kwargs: world.redis),
        log_event=lambda *_args, **_kwargs: None,
    )


def test_actual_worker_configuration_does_not_publish_startup_snapshot(world, monkeypatch):
    world.cosmos.document.update(enable_redis_cache=True, redis_url="unused.invalid")
    cache = load_cache_module(world, monkeypatch)
    snapshot = copy.deepcopy(world.cosmos.document)
    dependencies = cache_dependencies(cache, world)
    cache.configure_settings_store(snapshot, dependencies=dependencies)
    world.b.write(change(enabled=True))
    cache.configure_app_cache(snapshot, dependencies=dependencies)
    observed = cache.get_settings_cache()
    assert observed["enabled"]
    cache.update_settings_cache(snapshot)
    observed = world.c.read()
    assert observed["enabled"]
    assert not hasattr(cache, "APP_SETTINGS_CACHE")


def test_actual_cache_initialization_failure_keeps_write_requirement(world, monkeypatch):
    world.cosmos.document.update(enable_redis_cache=True, redis_url="unused.invalid")
    cache = load_cache_module(world, monkeypatch)

    def unavailable_client(**_kwargs):
        raise ValueError("Client cannot be created")

    cache.configure_app_cache(
        world.cosmos.document,
        dependencies=cache_dependencies(cache, world, unavailable_client),
    )
    assert cache.APP_SETTINGS_STORE.redis_required is True
    observed = cache.get_settings_cache()
    assert observed["enabled"] is False
    with pytest.raises(RuntimeError, match="Configured Redis is unavailable"):
        cache.APP_SETTINGS_STORE.write(change(enabled=True))
    assert world.cosmos.writes == 0
