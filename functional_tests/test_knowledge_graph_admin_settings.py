#!/usr/bin/env python3
# test_knowledge_graph_admin_settings.py
"""
Functional test for the knowledge graph admin settings.
Version: 1.0.353
Implemented in: 1.0.353

This test ensures that:
- the feature ships off, with the defaults the shared contract names;
- the classic pane and the V2 registry describe the same settings, and both save them
  normalized;
- the extraction model is re-checked against the available models when it is saved;
- every catalog model is unmeasured for now, a measured score is read strictly, the highest
  score is the suggestion, and a score never changes a model profile's revision;
- settings sent to a user who is not an administrator go through
  ``sanitize_settings_for_user()``, which removes endpoint secrets around these keys;
- the activity record of a toggle change names the workspace and what changed.
"""

import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = ROOT / "application" / "single_app"
sys.path.append(str(Path(__file__).resolve().parent))
# The real functions_settings: the stub in test_support.app_stubs has a pass-through sanitizer.
sys.path.insert(0, str(APP_ROOT))

import admin_settings_fields as registry  # noqa: E402
import functions_activity_logging as activity_logging  # noqa: E402
import functions_control_center_activity_display as activity_display  # noqa: E402
import functions_knowledge_graph_settings as knowledge_graph  # noqa: E402
import functions_model_capabilities as capabilities  # noqa: E402
import functions_model_catalog as catalog  # noqa: E402
import functions_settings  # noqa: E402
from admin_settings_nav import ADMIN_NAV  # noqa: E402
from test_file_sync_concurrent_write_safety import FakeContainer  # noqa: E402


SECTION = "knowledge-graph-section"
GROUP = "5b6d0c5e-4f3a-4b8e-9d2c-1a7e3f9b2c41"
EMPTY_SELECTION = {"endpoint_id": "", "model_id": "", "provider": ""}
CONTRACT_DEFAULTS = {
    "enable_knowledge_graph": False,
    "enable_knowledge_graph_personal": False,
    "enable_knowledge_graph_group": True,
    "enable_knowledge_graph_public": True,
    "knowledge_graph_require_workspace_assignment": True,
    "knowledge_graph_allowed_group_ids": [],
    "knowledge_graph_allowed_public_workspace_ids": [],
    "knowledge_graph_require_user_assignment": True,
    "knowledge_graph_allowed_user_ids": [],
    "knowledge_graph_extraction_model": "",
    "knowledge_graph_retained_versions": 2,
    **dict.fromkeys(knowledge_graph.KNOWLEDGE_GRAPH_SOURCE_SETTINGS, True),
    "knowledge_graph_theme_summaries": True,
    "knowledge_graph_tabular_max_values_per_column": 2000,
    "knowledge_graph_tabular_max_entities_per_file": 10000,
    "knowledge_graph_tabular_max_pairs_per_relationship": 20000,
    "knowledge_graph_tabular_max_tables_per_file": 100,
}
ENDPOINTS = [{
    "id": "endpoint-1", "name": "Primary", "provider": "aoai", "enabled": True,
    "models": [
        {"id": "model-1", "deploymentName": "gpt-4.1-prod", "modelName": "gpt-4.1", "enabled": True},
        {"id": "model-2", "deploymentName": "retired", "modelName": "gpt-4.1-mini", "enabled": False},
    ],
}]


def fields():
    return {field["key"]: field for section, field in registry.iter_fields() if section == SECTION and field.get("key")}


def pane():
    return (APP_ROOT / "templates" / "admin" / "_panes" / "knowledge-graph.html").read_text(encoding="utf-8")


def parse_int(raw, fallback, _field, default):
    for value in (raw, fallback):
        try:
            return int(value)
        except (TypeError, ValueError):
            continue
    return default


def parse_form(form, *, current=None, endpoints=ENDPOINTS, connections=True):
    return knowledge_graph.parse_knowledge_graph_admin_form(form, current or {}, endpoints, connections, parse_int)


# ---------------------------------------------------------------------------
# Defaults, navigation and the two admin surfaces
# ---------------------------------------------------------------------------

def test_the_registry_declares_the_contract_defaults():
    declared = fields()
    assert set(declared) == set(CONTRACT_DEFAULTS)
    for key, expected in CONTRACT_DEFAULTS.items():
        assert declared[key].get("default", "") == expected, key


def test_the_application_defaults_match_the_contract():
    source = (APP_ROOT / "functions_settings.py").read_text(encoding="utf-8")
    for key, expected in CONTRACT_DEFAULTS.items():
        assert f"        '{key}': {expected!r},\n" in source, key
    assert "'knowledge_graph_extraction_model_selection': {" in source


def test_the_tab_is_in_the_navigation():
    tabs = {tab["id"]: tab for group in ADMIN_NAV for tab in group["tabs"]}
    assert [section["id"] for section in tabs["knowledge-graph"]["sections"]] == [SECTION]


def test_the_classic_pane_and_the_registry_describe_the_same_settings():
    names = {name for name in re.findall(r'\sname="([^"]+)"', pane()) if "{" not in name}
    expected = {name for key in fields() for name in registry.LEGACY_FIELD_NAMES.get(key, [key])}
    assert names == expected
    assert '{% include "admin/_panes/knowledge-graph.html" %}' in (
        APP_ROOT / "templates" / "admin_settings.html"
    ).read_text(encoding="utf-8")


def test_the_classic_script_uses_only_ids_the_pane_has():
    source = (APP_ROOT / "static" / "js" / "admin" / "admin_settings.js").read_text(encoding="utf-8")
    body = "".join(
        source.split(f"function {name}(", 1)[1].split("\n}\n", 1)[0]
        for name in ("setupKnowledgeGraphSettings", "setupKnowledgeGraphIndexStatus")
    )
    source = (APP_ROOT / "static" / "js" / "admin" / "admin_model_endpoints.js").read_text(encoding="utf-8")
    ids = set(re.findall(r"getElementById\('([^']+)'\)", body))
    ids |= {found for found in re.findall(r'getElementById\("([^"]+)"\)', source) if "knowledge" in found}
    assert len(ids) == 33
    # The index message stands with those of the other search indexes, at the top of the page.
    markup = pane() + (APP_ROOT / "templates" / "admin_settings.html").read_text(encoding="utf-8")
    assert [identifier for identifier in sorted(ids) if f'id="{identifier}"' not in markup] == []


# ---------------------------------------------------------------------------
# Saving
# ---------------------------------------------------------------------------

def test_the_classic_form_saves_normalized_values():
    updates, warnings = parse_form({
        "enable_knowledge_graph": "on",
        "enable_knowledge_graph_group": "on",
        "knowledge_graph_allowed_group_ids": f'["{GROUP}", "not-a-group", "{GROUP}"]',
        "knowledge_graph_allowed_public_workspace_ids": '["public-1", " public-1 ", ""]',
        "knowledge_graph_require_user_assignment": "on",
        "knowledge_graph_allowed_user_ids": '["user-1", " user-1 ", "user-2"]',
        "knowledge_graph_extraction_model": '["endpoint-1","model-1"]',
        "knowledge_graph_extraction_model_selection_json":
            '{"endpoint_id": "endpoint-1", "model_id": "model-1", "provider": "AOAI"}',
        "knowledge_graph_retained_versions": "4",
        "knowledge_graph_tabular_max_values_per_column": "500",
        "knowledge_graph_tabular_max_entities_per_file": "0",
        "knowledge_graph_tabular_max_tables_per_file": "99999",
    })
    assert warnings == []
    assert updates == {
        "enable_knowledge_graph": True,
        "enable_knowledge_graph_personal": False,
        "enable_knowledge_graph_group": True,
        "enable_knowledge_graph_public": False,
        "knowledge_graph_require_workspace_assignment": False,
        "knowledge_graph_allowed_group_ids": [GROUP],
        "knowledge_graph_allowed_public_workspace_ids": ["public-1"],
        "knowledge_graph_require_user_assignment": True,
        "knowledge_graph_allowed_user_ids": ["user-1", "user-2"],
        "knowledge_graph_extraction_model": "gpt-4.1-prod",
        "knowledge_graph_extraction_model_selection":
            {"endpoint_id": "endpoint-1", "model_id": "model-1", "provider": "aoai"},
        "knowledge_graph_retained_versions": 4,
        "knowledge_graph_theme_summaries": False,
        **dict.fromkeys(knowledge_graph.KNOWLEDGE_GRAPH_SOURCE_SETTINGS, False),
        "knowledge_graph_tabular_max_values_per_column": 500,
        "knowledge_graph_tabular_max_entities_per_file": 1,
        "knowledge_graph_tabular_max_pairs_per_relationship": 20000,
        "knowledge_graph_tabular_max_tables_per_file": 1000,
    }


@pytest.mark.parametrize("model_id,endpoint_id", [("model-2", "endpoint-1"), ("gone", "endpoint-1"), ("model-1", "gone")])
def test_an_unavailable_model_is_cleared_with_a_warning(model_id, endpoint_id):
    updates, warnings = parse_form({"knowledge_graph_extraction_model_selection_json":
                                    f'{{"endpoint_id": "{endpoint_id}", "model_id": "{model_id}"}}'})
    assert updates["knowledge_graph_extraction_model_selection"] == EMPTY_SELECTION
    assert updates["knowledge_graph_extraction_model"] == ""
    assert len(warnings) == 1 and warnings[0].startswith("Knowledge graph extraction model")


@pytest.mark.parametrize("raw", ["not json", "[1]", "null"])
def test_an_unreadable_selection_keeps_the_stored_model(raw):
    stored = {"endpoint_id": "endpoint-1", "model_id": "model-1", "provider": "aoai"}
    updates, warnings = parse_form(
        {"knowledge_graph_extraction_model_selection_json": raw},
        current={"knowledge_graph_extraction_model_selection": stored},
    )
    assert updates["knowledge_graph_extraction_model_selection"] == stored
    assert warnings == ["The knowledge graph extraction model could not be read, so it was not changed."]


def test_a_classic_deployment_is_saved_by_name_while_connections_are_off():
    updates, warnings = parse_form({"knowledge_graph_extraction_model": " gpt-4.1-prod "}, connections=False)
    assert updates["knowledge_graph_extraction_model"] == "gpt-4.1-prod"
    assert updates["knowledge_graph_extraction_model_selection"] == EMPTY_SELECTION
    assert warnings == []


@pytest.mark.parametrize("settings,expected", [
    ({"enable_multi_model_endpoints": True, "knowledge_graph_extraction_model": "gpt-4.1-prod",
      "knowledge_graph_extraction_model_selection": {"endpoint_id": "e", "model_id": "m", "provider": "aoai"}},
     {"endpoint_id": "e", "model_id": "m", "provider": "aoai"}),
    ({"enable_multi_model_endpoints": False, "knowledge_graph_extraction_model": "gpt-4.1-prod"},
     {"endpoint_id": "", "model_id": "gpt-4.1-prod", "provider": "aoai"}),
    ({"enable_multi_model_endpoints": True, "knowledge_graph_extraction_model": "gpt-4.1-prod"}, EMPTY_SELECTION),
    ({"enable_multi_model_endpoints": True,
      "knowledge_graph_extraction_model_selection": {"endpoint_id": "e", "model_id": ""}}, EMPTY_SELECTION),
    ({}, EMPTY_SELECTION),
])
def test_callers_read_one_model_selection(settings, expected):
    assert knowledge_graph.get_knowledge_graph_extraction_model_selection(settings) == expected


@pytest.mark.parametrize("raw,expected", [("0", 1), ("-3", 1), ("99", 10), ("", 2), ("x", 2)])
def test_the_number_of_versions_is_kept_in_range(raw, expected):
    assert parse_form({"knowledge_graph_retained_versions": raw})[0]["knowledge_graph_retained_versions"] == expected


def test_the_v2_registry_accepts_and_checks_the_same_settings():
    current = {"enable_multi_model_endpoints": True, "model_endpoints": ENDPOINTS}
    result = registry.normalize_admin_settings_updates({
        "enable_knowledge_graph": True,
        "knowledge_graph_allowed_group_ids": [GROUP, "not-a-group"],
        "knowledge_graph_allowed_user_ids": ["user-1", " user-1 ", ""],
        "knowledge_graph_extraction_model": "gpt-4.1-prod",
        "knowledge_graph_extraction_model_selection": {"endpoint_id": "endpoint-1", "model_id": "model-1"},
    }, current)
    updates, errors = result[0], result[1]
    assert not errors, errors
    assert updates["knowledge_graph_allowed_group_ids"] == [GROUP]
    assert updates["knowledge_graph_allowed_user_ids"] == ["user-1"]
    assert updates["knowledge_graph_extraction_model"] == "gpt-4.1-prod"
    assert updates["knowledge_graph_extraction_model_selection"] == {
        "endpoint_id": "endpoint-1", "model_id": "model-1", "provider": "aoai",
    }
    result = registry.normalize_admin_settings_updates({
        "knowledge_graph_extraction_model": "retired",
        "knowledge_graph_extraction_model_selection": {"endpoint_id": "endpoint-1", "model_id": "model-2"},
    }, current)
    assert "knowledge_graph_extraction_model" in result[1]


# ---------------------------------------------------------------------------
# The extraction score
# ---------------------------------------------------------------------------

def test_every_catalog_model_is_unmeasured_for_now():
    profiles = catalog.get_effective_model_profiles({})
    assert profiles
    assert {profile["graph_extraction_score"] for profile in profiles} == {None}


@pytest.mark.parametrize("stored,expected", [
    (0, 0), (3, 3), (5, 5), (6, None), (-1, None), (True, None), (4.0, None), ("4", None), (None, None),
])
def test_a_score_is_a_whole_number_from_0_to_5(stored, expected):
    records = [{"id": "gpt-4.1", "verifiedAliases": [], "graphExtractionScore": stored}]
    assert capabilities.resolve_model_graph_extraction_score("gpt-4.1", catalog_records=records) == expected


def test_a_score_is_not_borrowed_from_a_similar_model():
    records = [{"id": "gpt-4.1", "verifiedAliases": [], "graphExtractionScore": 5}]
    assert capabilities.resolve_model_graph_extraction_score("gpt-4.1-mini", catalog_records=records) is None


def test_a_new_score_does_not_change_a_profile_revision(monkeypatch):
    before = {profile["id"]: profile["revision"] for profile in catalog.built_in_profiles()}
    records = [{**record, "graphExtractionScore": 4} for record in capabilities.get_model_capability_catalog_records()]
    monkeypatch.setattr(catalog, "get_model_capability_catalog_records", lambda: records)
    after = catalog.built_in_profiles()
    assert {profile["graph_extraction_score"] for profile in after} == {4}
    assert {profile["id"]: profile["revision"] for profile in after} == before


def suggested(scores):
    entries = knowledge_graph.mark_suggested_graph_extraction_model([{"graph_extraction_score": s} for s in scores])
    return [entry["graph_extraction_suggested"] for entry in entries]


def test_the_highest_measured_score_is_suggested():
    assert suggested([None, 3, 5, 5, 4]) == [False, False, True, False, False]
    assert suggested([None, None]) == [False, False]
    assert suggested([0, None]) == [False, False]
    assert suggested([]) == []


def test_the_classic_page_scores_only_the_models_made_available(monkeypatch):
    monkeypatch.setattr(knowledge_graph, "resolve_model_graph_extraction_score", lambda model: 4)
    connections = {"enable_multi_model_endpoints": True, "model_endpoints": ENDPOINTS}
    assert knowledge_graph.build_graph_extraction_model_scores(connections) == [
        {"endpoint_id": "endpoint-1", "model_id": "model-1", "graph_extraction_score": 4,
         "graph_extraction_suggested": True},
    ]
    classic = {"gpt_model": {"selected": [{"deploymentName": "gpt-4.1-prod", "modelName": "gpt-4.1"}]}}
    assert [entry["model_id"] for entry in knowledge_graph.build_graph_extraction_model_scores(classic)] == ["gpt-4.1-prod"]
    assert knowledge_graph.build_graph_extraction_model_scores(None) == []


# ---------------------------------------------------------------------------
# What leaves the server
# ---------------------------------------------------------------------------

def test_the_settings_survive_sanitizing_without_exposing_secrets():
    sanitized = functions_settings.sanitize_settings_for_user({
        "enable_knowledge_graph": True,
        "knowledge_graph_retained_versions": 2,
        "model_endpoints": [{"id": "endpoint-1", "provider": "aoai", "auth": {"api_key": "sk-secret"}, "models": []}],
        "azure_openai_gpt_key": "sk-secret",
        "knowledge_graph_allowed_user_ids": ["user-1"],
    })
    assert "knowledge_graph_allowed_user_ids" not in sanitized, "Who is on the list is for administrators."
    assert sanitized["enable_knowledge_graph"] is True
    assert "sk-secret" not in repr(sanitized)


def test_the_non_admin_reads_are_sanitized():
    """The bootstrap gives a user only flags built from sanitized settings, and the user settings
    read, which carries ``knowledge_graph_enabled``, sanitizes what it returns."""
    bootstrap = (APP_ROOT / "route_backend_v2.py").read_text(encoding="utf-8")
    assert "features = _build_feature_flags(public_settings, per_user_overrides)" in bootstrap
    assert re.search(r"public_settings = .*sanitize_settings_for_user\(settings\)", bootstrap)
    assert re.search(r'"enable_knowledge_graph_personal": measure\(\s*"knowledge_graph_personal",\s*'
                     r'is_knowledge_graph_allowed_for_scope,\s*"personal",\s*user_id,\s*settings,', bootstrap)
    users = (APP_ROOT / "route_backend_users.py").read_text(encoding="utf-8")
    assert "public_user_settings = sanitize_settings_for_user(user_settings_data)" in users


# ---------------------------------------------------------------------------
# The activity record
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("scope,old,new,action", [
    ("group", {"enabled": False}, {"enabled": True}, "enabled"),
    ("public", {"enabled": True}, {"enabled": False}, "disabled"),
    ("group", {"enabled": True, "include_conversations": False},
     {"enabled": True, "include_conversations": True}, "updated"),
    ("personal", {"enabled": False}, {"enabled": True}, "enabled"),
])
def test_the_activity_record_names_the_workspace_and_the_change(monkeypatch, scope, old, new, action):
    container = FakeContainer("cosmos_activity_logs_container", "user_id")
    monkeypatch.setattr(activity_logging, "cosmos_activity_logs_container", container)
    monkeypatch.setattr(activity_logging, "log_event", lambda *args, **kwargs: None)
    activity_logging.log_knowledge_graph_settings_change("user-1", scope, "scope-1", old, new, workspace_name="Research")
    [record] = container.records.values()
    assert record["activity_type"] == "knowledge_graph_settings_change"
    assert record["action"] == action
    assert record["user_id"] == "user-1"
    assert record["workspace_type"] == scope
    assert record["workspace_context"]["group_id"] == ("scope-1" if scope == "group" else None)
    assert record["workspace_context"]["public_workspace_id"] == ("scope-1" if scope == "public" else None)
    assert record["knowledge_graph"] == {"old": old, "new": new}
    described = activity_display.describe_activity(record)
    assert described["label"] == "Knowledge graph setting changed"
    assert described["category"] == "data"


def test_an_administrators_access_change_is_recorded_with_what_changed(monkeypatch):
    before = {
        "enable_knowledge_graph": True, "knowledge_graph_allowed_user_ids": ["user-1", "user-2"],
        "knowledge_graph_allowed_group_ids": [GROUP],
    }
    describe = knowledge_graph.describe_knowledge_graph_access_changes
    assert describe(before, {}) == {}
    assert describe(before, {"knowledge_graph_allowed_user_ids": ["user-2", "user-1"], "enable_knowledge_graph": True}) == {}
    assert describe({}, {"enable_knowledge_graph_group": True, "knowledge_graph_require_user_assignment": True}) == {}
    changes = describe(before, {
        "knowledge_graph_allowed_user_ids": ["user-2", "user-3"], "knowledge_graph_require_user_assignment": False,
    })
    assert changes == {
        "knowledge_graph_allowed_user_ids": {"added": ["user-3"], "removed": ["user-1"]},
        "knowledge_graph_require_user_assignment": {"from": True, "to": False},
    }
    assert describe({}, {"knowledge_graph_personal_include_memories": False}) == {
        "knowledge_graph_personal_include_memories": {"from": True, "to": False},
    }
    container = FakeContainer("cosmos_activity_logs_container", "user_id")
    monkeypatch.setattr(activity_logging, "cosmos_activity_logs_container", container)
    monkeypatch.setattr(activity_logging, "log_event", lambda *args, **kwargs: None)
    assert activity_logging.log_knowledge_graph_access_change("admin-1", "admin@example.com", {}) is False
    assert not container.records
    activity_logging.log_knowledge_graph_access_change("admin-1", "admin@example.com", changes)
    [record] = container.records.values()
    assert record["activity_type"] == "admin_action" and "knowledge_graph_access_updated" in repr(record)
    assert "user-3" in repr(record)


def test_both_admin_saves_record_an_access_change():
    for name in ("route_frontend_admin_settings.py", "route_backend_v2.py"):
        source = (APP_ROOT / name).read_text(encoding="utf-8")
        assert source.count("= describe_knowledge_graph_access_changes(") == 1, name
        assert len(re.findall(r"^\s+log_knowledge_graph_access_change\(", source, re.MULTILINE)) == 1, name


def test_a_failed_activity_write_does_not_fail_the_change(monkeypatch):
    def refuse(body):
        raise RuntimeError("storage unavailable")

    logged = []
    monkeypatch.setattr(activity_logging, "cosmos_activity_logs_container", SimpleNamespace(create_item=refuse))
    monkeypatch.setattr(activity_logging, "log_event", lambda *args, **kwargs: logged.append(kwargs))
    activity_logging.log_knowledge_graph_settings_change("user-1", "group", GROUP, {"enabled": False}, {"enabled": True})
    assert logged and logged[0]["extra"]["error_type"] == "RuntimeError"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
