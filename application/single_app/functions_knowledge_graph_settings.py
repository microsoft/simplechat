# functions_knowledge_graph_settings.py
"""Whether the knowledge graph is on for a workspace, decided in one place.

``is_knowledge_graph_enabled_for_scope`` answers every "is it on" question. No other
module reads the ``enable_knowledge_graph*`` and ``knowledge_graph_*`` settings, or a
workspace's stored toggle, to decide enablement. All of these must hold:

1. ``enable_knowledge_graph``, the master switch;
2. the switch for the scope type: ``enable_knowledge_graph_personal``,
   ``enable_knowledge_graph_group`` or ``enable_knowledge_graph_public``;
3. for a group or public workspace while ``knowledge_graph_require_workspace_assignment``
   is on (its default), the workspace is on its allowlist. For a personal workspace while
   ``knowledge_graph_require_user_assignment`` is on (its default), the user is on
   ``knowledge_graph_allowed_user_ids``. A missing setting counts as on, so an incomplete
   settings document never opens the feature to everyone;
4. the owner's own choice: ``knowledge_graph.enabled`` on the group or public workspace
   record, or ``knowledge_graph_enabled`` in the user's settings.

``is_knowledge_graph_allowed_for_scope`` is the administrator's part alone, steps 1 to 3.
It decides whether an owner is offered the toggle. An owner's stored choice is kept while
administrators disallow the workspace, and has no effect until they allow it again.

What a graph includes beside documents is decided here too, by
``get_knowledge_graph_sources_for_scope``. A kind of source is included when the workspace type
can hold it, administrators allow it for that type and the owner has not switched it off. Each
is on until someone turns it off, so a missing value counts as on. The settings are named
``knowledge_graph_<workspace type>_include_<name>``, an owner's switches ``include_<name>`` on
the workspace record and ``knowledge_graph_include_<name>`` in the user's settings.

An unknown scope type or an empty id is never enabled. A failed read of the workspace
record is raised, not reported as "off": a caller that removes a graph when the feature is
turned off must not act on a storage error.
"""

import json

import functions_settings
from functions_ai_connections import filter_model_endpoints_by_capability, supports_model_capability
from functions_model_capabilities import resolve_model_graph_extraction_score
from functions_model_endpoint_types import resolve_model_endpoint_request_model


KNOWLEDGE_GRAPH_SCOPE_PERSONAL = "personal"
KNOWLEDGE_GRAPH_SCOPE_GROUP = "group"
KNOWLEDGE_GRAPH_SCOPE_PUBLIC = "public"
KNOWLEDGE_GRAPH_SCOPE_TYPES = (
    KNOWLEDGE_GRAPH_SCOPE_PERSONAL,
    KNOWLEDGE_GRAPH_SCOPE_GROUP,
    KNOWLEDGE_GRAPH_SCOPE_PUBLIC,
)
KNOWLEDGE_GRAPH_USER_SETTING = "knowledge_graph_enabled"
# The kinds of source each kind of graph can hold beside documents.
KNOWLEDGE_GRAPH_SOURCES_BY_SCOPE = {
    KNOWLEDGE_GRAPH_SCOPE_PERSONAL: ("conversation", "memory", "generated_file", "prompt", "agent"),
    KNOWLEDGE_GRAPH_SCOPE_GROUP: ("conversation", "generated_file", "prompt", "agent"),
    KNOWLEDGE_GRAPH_SCOPE_PUBLIC: ("prompt",),
}
_SOURCE_FIELDS = {
    "conversation": "include_conversations", "memory": "include_memories",
    "generated_file": "include_generated_files", "prompt": "include_prompts", "agent": "include_agents",
}
KNOWLEDGE_GRAPH_RETAINED_VERSIONS_DEFAULT = 2
KNOWLEDGE_GRAPH_RETAINED_VERSIONS_MIN = 1
KNOWLEDGE_GRAPH_RETAINED_VERSIONS_MAX = 10
# How much of one spreadsheet may enter a graph: ``{limit: (default, highest)}``. The setting of a
# limit is its name after ``knowledge_graph_tabular_``.
KNOWLEDGE_GRAPH_TABULAR_LIMITS = {
    "max_values_per_column": (2000, 20000),
    "max_entities_per_file": (10000, 50000),
    "max_pairs_per_relationship": (20000, 100000),
    "max_tables_per_file": (100, 1000),
}


def _scope_id(scope_id):
    return scope_id.strip() if isinstance(scope_id, str) else ""


def is_knowledge_graph_allowed_for_scope(scope_type, scope_id, settings=None):
    """Whether administrators let this workspace use the knowledge graph.

    This says nothing about the owner's own toggle; it is what decides if the toggle is
    offered.
    """
    scope_id = _scope_id(scope_id)
    if scope_type not in KNOWLEDGE_GRAPH_SCOPE_TYPES or not scope_id:
        return False
    source = functions_settings.get_settings() if settings is None else settings
    if not isinstance(source, dict) or not source.get("enable_knowledge_graph", False):
        return False
    if scope_type == KNOWLEDGE_GRAPH_SCOPE_PERSONAL:
        if not source.get("enable_knowledge_graph_personal", False):
            return False
        if not source.get("knowledge_graph_require_user_assignment", True):
            return True
        return scope_id in functions_settings.normalize_knowledge_graph_allowed_user_ids(
            source.get("knowledge_graph_allowed_user_ids")
        )
    if not source.get(f"enable_knowledge_graph_{scope_type}", True):
        return False
    if not source.get("knowledge_graph_require_workspace_assignment", True):
        return True
    if scope_type == KNOWLEDGE_GRAPH_SCOPE_GROUP:
        allowed = functions_settings.normalize_knowledge_graph_allowed_group_ids(
            source.get("knowledge_graph_allowed_group_ids")
        )
    else:
        allowed = functions_settings.normalize_knowledge_graph_allowed_public_workspace_ids(
            source.get("knowledge_graph_allowed_public_workspace_ids")
        )
    return scope_id in allowed


def knowledge_graph_source_setting(scope_type, source_type):
    """The administrator's setting that allows a kind of source for a kind of workspace."""
    return f"knowledge_graph_{scope_type}_{_SOURCE_FIELDS[source_type]}"


KNOWLEDGE_GRAPH_SOURCE_SETTINGS = tuple(
    knowledge_graph_source_setting(scope_type, source_type)
    for scope_type, source_types in KNOWLEDGE_GRAPH_SOURCES_BY_SCOPE.items() for source_type in source_types
)
KNOWLEDGE_GRAPH_USER_SOURCE_SETTINGS = tuple(
    f"knowledge_graph_{_SOURCE_FIELDS[source_type]}"
    for source_type in KNOWLEDGE_GRAPH_SOURCES_BY_SCOPE[KNOWLEDGE_GRAPH_SCOPE_PERSONAL]
)


def knowledge_graph_workspace_fields(scope_type):
    """The toggles a group's or public workspace's owner has."""
    return ("enabled", *(_SOURCE_FIELDS[source_type] for source_type in KNOWLEDGE_GRAPH_SOURCES_BY_SCOPE[scope_type]))


def get_workspace_knowledge_graph_settings(workspace, scope_type):
    """A group or public workspace record's toggles: the graph is off, and each source on, until stored otherwise."""
    stored = workspace.get("knowledge_graph") if isinstance(workspace, dict) else None
    stored = stored if isinstance(stored, dict) else {}
    return {
        field: stored.get(field) is True if field == "enabled" else stored.get(field) is not False
        for field in knowledge_graph_workspace_fields(scope_type)
    }


def get_personal_knowledge_graph_settings(user_settings):
    """The same toggles from a user's settings, for their personal workspace."""
    stored = user_settings if isinstance(user_settings, dict) else {}
    return {
        "enabled": stored.get(KNOWLEDGE_GRAPH_USER_SETTING) is True,
        **{name.removeprefix("knowledge_graph_"): stored.get(name) is not False
           for name in KNOWLEDGE_GRAPH_USER_SOURCE_SETTINGS},
    }


def get_allowed_knowledge_graph_sources(scope_type, settings=None):
    """The kinds of source administrators allow for this kind of workspace, in a fixed order."""
    source = functions_settings.get_settings() if settings is None else settings
    source = source if isinstance(source, dict) else {}
    return [
        source_type for source_type in KNOWLEDGE_GRAPH_SOURCES_BY_SCOPE.get(scope_type, ())
        if source.get(knowledge_graph_source_setting(scope_type, source_type), True) is not False
    ]


def get_knowledge_graph_sources_for_scope(scope_type, scope_id, settings=None):
    """The kinds of source this workspace's graph includes: allowed, and not switched off by its owner.

    It does not say whether the graph itself is on. A failed read of the owner's record is raised.
    """
    allowed = get_allowed_knowledge_graph_sources(scope_type, settings)
    toggles = _owner_toggles(scope_type, _scope_id(scope_id)) if allowed else {}
    return [source_type for source_type in allowed if toggles[_SOURCE_FIELDS[source_type]]]


def _owner_toggles(scope_type, scope_id):
    # The record readers are imported here, not at the top, so the group and public settings
    # policies, which decide only from the values they are given, can import this module
    # without loading the workspace storage modules.
    if scope_type == KNOWLEDGE_GRAPH_SCOPE_PERSONAL:
        # The snapshot reader never creates or repairs the document, and a background job
        # has no signed-in user to match.
        document = functions_settings.read_user_settings_snapshot(scope_id, allow_cross_user=True)
        return get_personal_knowledge_graph_settings(document.get("settings"))
    if scope_type == KNOWLEDGE_GRAPH_SCOPE_GROUP:
        from functions_group import find_group_by_id

        workspace = find_group_by_id(scope_id)
    else:
        from functions_public_workspaces import find_public_workspace_by_id

        workspace = find_public_workspace_by_id(scope_id)
    return get_workspace_knowledge_graph_settings(workspace, scope_type)


def is_knowledge_graph_enabled_for_scope(scope_type, scope_id, settings=None):
    """Whether the knowledge graph is on for this workspace: allowed by administrators and
    turned on by its owner. The workspace record is read only when administrators allow it."""
    if not is_knowledge_graph_allowed_for_scope(scope_type, scope_id, settings):
        return False
    return _owner_toggles(scope_type, _scope_id(scope_id))["enabled"]


# ---------------------------------------------------------------------------
# The extraction model
# ---------------------------------------------------------------------------

def resolve_knowledge_graph_extraction_model_selection(selection, endpoints, multi_endpoint_enabled=True):
    """Re-resolve the graph extraction model. See ``functions_settings.resolve_model_selection``."""
    return functions_settings.resolve_model_selection(
        selection, endpoints, multi_endpoint_enabled, label="Knowledge graph extraction model",
    )


def get_knowledge_graph_extraction_model_selection(settings=None):
    """The chosen extraction model as ``{endpoint_id, model_id, provider}``, empty when none is chosen.

    This is the ``model_selection`` the extraction functions take. While AI Connections are
    off the stored selection is empty and the model is a classic deployment, so its name is
    returned as ``model_id`` with no endpoint.
    """
    source = functions_settings.get_settings() if settings is None else settings
    source = source if isinstance(source, dict) else {}
    stored = source.get("knowledge_graph_extraction_model_selection")
    stored = stored if isinstance(stored, dict) else {}
    selection = {field: str(stored.get(field) or "").strip() for field in ("endpoint_id", "model_id", "provider")}
    if source.get("enable_multi_model_endpoints", False):
        return selection if selection["endpoint_id"] and selection["model_id"] else dict.fromkeys(selection, "")
    deployment = str(source.get("knowledge_graph_extraction_model") or "").strip()
    return {"endpoint_id": "", "model_id": deployment, "provider": "aoai" if deployment else ""}


def get_knowledge_graph_tabular_settings(settings=None):
    """Return the four spreadsheet limits by name, each within its range."""
    if settings is None:
        settings = functions_settings.get_settings()
    limits = {}
    for name, (default, highest) in KNOWLEDGE_GRAPH_TABULAR_LIMITS.items():
        value = settings.get(f"knowledge_graph_tabular_{name}", default)
        limits[name] = min(max(value, 1), highest) if type(value) is int else default
    return limits


def mark_suggested_graph_extraction_model(entries):
    """Set ``graph_extraction_suggested`` on each entry: ``True`` for the highest measured score.

    An unmeasured model is never suggested, and neither is one that scored 0, so nothing is
    suggested until a model is measured. The first of several equal entries wins, so the
    suggestion follows the order the picker shows.
    """
    best = None
    for entry in entries:
        entry["graph_extraction_suggested"] = False
        score = entry.get("graph_extraction_score")
        if type(score) is int and score > 0 and (best is None or score > best["graph_extraction_score"]):
            best = entry
    if best is not None:
        best["graph_extraction_suggested"] = True
    return entries


def _available_extraction_models(settings):
    """``(endpoint_id, model_id, model)`` for each chat model administrators have made available.

    A classic deployment, used while AI Connections are off, has no endpoint and is named by
    its deployment.
    """
    if settings.get("enable_multi_model_endpoints", bool(settings.get("model_endpoints"))):
        for endpoint in filter_model_endpoints_by_capability(settings.get("model_endpoints")):
            for model in endpoint.get("models") or []:
                if model.get("enabled", True):
                    yield str(endpoint.get("id") or ""), str(model.get("id") or ""), model
        return
    if settings.get("enable_gpt_apim", False):
        models = [name.strip() for name in str(settings.get("azure_apim_gpt_deployment") or "").split(",")]
    else:
        selected = settings.get("gpt_model")
        models = (selected.get("selected") if isinstance(selected, dict) else None) or []
    for model in models:
        name = model if isinstance(model, str) else (model.get("deploymentName") or model.get("deployment") or "")
        if name and supports_model_capability(model, "chat", "aoai"):
            yield "", str(name), model


def build_graph_extraction_model_scores(settings):
    """The scores the classic settings page shows next to each available extraction model."""
    source = settings if isinstance(settings, dict) else {}
    return mark_suggested_graph_extraction_model([
        {
            "endpoint_id": endpoint_id,
            "model_id": model_id,
            "graph_extraction_score": resolve_model_graph_extraction_score(model),
        }
        for endpoint_id, model_id, model in _available_extraction_models(source)
    ])


# ---------------------------------------------------------------------------
# The classic settings form
# ---------------------------------------------------------------------------

def _submitted_model_selection(form_data, current):
    """``(selection, warning)`` from the form's hidden field, keeping the stored one if it is unreadable."""
    raw = form_data.get("knowledge_graph_extraction_model_selection_json") or "{}"
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        parsed = None
    if isinstance(parsed, dict):
        return parsed, None
    return (
        current.get("knowledge_graph_extraction_model_selection") or {},
        "The knowledge graph extraction model could not be read, so it was not changed.",
    )


def parse_knowledge_graph_admin_form(form_data, current, endpoints, multi_endpoint_enabled, parse_int):
    """Read the knowledge graph fields of the classic settings form.

    Returns ``(updates, warnings)``: the settings to store and any messages to show the
    administrator. ``parse_int(raw, fallback, field, default)`` is the form handler's own
    integer reader.
    """
    warnings = []
    selection, warning = _submitted_model_selection(form_data, current)
    if warning:
        warnings.append(warning)
    selection, reason = resolve_knowledge_graph_extraction_model_selection(
        selection, endpoints, multi_endpoint_enabled=multi_endpoint_enabled,
    )
    if reason:
        warnings.append(reason)

    if not multi_endpoint_enabled:
        model_name = str(form_data.get("knowledge_graph_extraction_model") or "").strip()
    elif selection["model_id"]:
        endpoint = next(entry for entry in endpoints if entry.get("id") == selection["endpoint_id"])
        model = next(entry for entry in endpoint["models"] if entry.get("id") == selection["model_id"])
        model_name = str(resolve_model_endpoint_request_model(endpoint, model) or "").strip()
    else:
        model_name = ""

    retained = parse_int(
        form_data.get("knowledge_graph_retained_versions"),
        current.get("knowledge_graph_retained_versions", KNOWLEDGE_GRAPH_RETAINED_VERSIONS_DEFAULT),
        "knowledge_graph_retained_versions",
        KNOWLEDGE_GRAPH_RETAINED_VERSIONS_DEFAULT,
    )
    updates = {
        key: form_data.get(key) == "on"
        for key in (
            "enable_knowledge_graph",
            "enable_knowledge_graph_personal",
            "enable_knowledge_graph_group",
            "enable_knowledge_graph_public",
            "knowledge_graph_require_workspace_assignment",
            "knowledge_graph_require_user_assignment",
            "knowledge_graph_theme_summaries",
            *KNOWLEDGE_GRAPH_SOURCE_SETTINGS,
        )
    }
    updates.update({
        "knowledge_graph_allowed_group_ids": functions_settings.normalize_knowledge_graph_allowed_group_ids(
            form_data.get("knowledge_graph_allowed_group_ids", "")
        ),
        "knowledge_graph_allowed_public_workspace_ids": (
            functions_settings.normalize_knowledge_graph_allowed_public_workspace_ids(
                form_data.get("knowledge_graph_allowed_public_workspace_ids", "")
            )
        ),
        "knowledge_graph_allowed_user_ids": functions_settings.normalize_knowledge_graph_allowed_user_ids(
            form_data.get("knowledge_graph_allowed_user_ids", "")
        ),
        "knowledge_graph_extraction_model": model_name,
        "knowledge_graph_extraction_model_selection": selection,
        "knowledge_graph_retained_versions": min(
            max(retained, KNOWLEDGE_GRAPH_RETAINED_VERSIONS_MIN), KNOWLEDGE_GRAPH_RETAINED_VERSIONS_MAX,
        ),
    })
    submitted = {
        key: parse_int(form_data.get(key), current.get(key, default), key, default)
        for key, default in (
            (f"knowledge_graph_tabular_{name}", default)
            for name, (default, _highest) in KNOWLEDGE_GRAPH_TABULAR_LIMITS.items()
        )
    }
    updates.update({
        f"knowledge_graph_tabular_{name}": value
        for name, value in get_knowledge_graph_tabular_settings(submitted).items()
    })
    return updates, warnings


# ---------------------------------------------------------------------------
# Recording who may use it
# ---------------------------------------------------------------------------

_ACCESS_SWITCHES = {
    "enable_knowledge_graph": False, "enable_knowledge_graph_personal": False,
    "enable_knowledge_graph_group": True, "enable_knowledge_graph_public": True,
    "knowledge_graph_require_workspace_assignment": True, "knowledge_graph_require_user_assignment": True,
    **dict.fromkeys(KNOWLEDGE_GRAPH_SOURCE_SETTINGS, True),
}


def describe_knowledge_graph_access_changes(before, after):
    """What a settings save changed about who may use the knowledge graph, and with which sources.

    Empty when nothing did.

    ``after`` may hold only the saved keys. A switch is ``{"from", "to"}``, and a list is
    ``{"added", "removed"}`` with the ids.
    """
    changes = {}
    for key, default in _ACCESS_SWITCHES.items():
        old, new = bool(before.get(key, default)), bool(after.get(key, before.get(key, default)))
        if old != new:
            changes[key] = {"from": old, "to": new}
    for key, normalize in (
        ("knowledge_graph_allowed_group_ids", functions_settings.normalize_knowledge_graph_allowed_group_ids),
        ("knowledge_graph_allowed_public_workspace_ids",
         functions_settings.normalize_knowledge_graph_allowed_public_workspace_ids),
        ("knowledge_graph_allowed_user_ids", functions_settings.normalize_knowledge_graph_allowed_user_ids),
    ):
        old, new = normalize(before.get(key)), normalize(after.get(key, before.get(key)))
        if set(old) != set(new):
            changes[key] = {
                "added": [item for item in new if item not in old],
                "removed": [item for item in old if item not in new],
            }
    return changes


__all__ = [
    "KNOWLEDGE_GRAPH_RETAINED_VERSIONS_DEFAULT",
    "KNOWLEDGE_GRAPH_RETAINED_VERSIONS_MAX",
    "KNOWLEDGE_GRAPH_RETAINED_VERSIONS_MIN",
    "KNOWLEDGE_GRAPH_SCOPE_GROUP",
    "KNOWLEDGE_GRAPH_SCOPE_PERSONAL",
    "KNOWLEDGE_GRAPH_SCOPE_PUBLIC",
    "KNOWLEDGE_GRAPH_SCOPE_TYPES",
    "KNOWLEDGE_GRAPH_SOURCES_BY_SCOPE",
    "KNOWLEDGE_GRAPH_SOURCE_SETTINGS",
    "KNOWLEDGE_GRAPH_USER_SETTING",
    "KNOWLEDGE_GRAPH_USER_SOURCE_SETTINGS",
    "build_graph_extraction_model_scores",
    "describe_knowledge_graph_access_changes",
    "get_allowed_knowledge_graph_sources",
    "get_knowledge_graph_extraction_model_selection",
    "get_knowledge_graph_sources_for_scope",
    "get_personal_knowledge_graph_settings",
    "get_workspace_knowledge_graph_settings",
    "is_knowledge_graph_allowed_for_scope",
    "is_knowledge_graph_enabled_for_scope",
    "knowledge_graph_source_setting",
    "knowledge_graph_workspace_fields",
    "mark_suggested_graph_extraction_model",
    "parse_knowledge_graph_admin_form",
    "resolve_knowledge_graph_extraction_model_selection",
]
