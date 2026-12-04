# functions_chat_links.py
"""Storage and authorization for compact workspace chat launch links."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import logging
import secrets

from azure.cosmos.exceptions import (
    CosmosResourceExistsError,
    CosmosResourceNotFoundError,
)

from chat_link_contract import (
    CHAT_LINK_LIFETIME_DAYS,
    CHAT_LINK_WORKSPACE_MANAGER_ROLES,
    CHAT_LINKS_DISABLED_REASON,
    chat_links_enabled,
    normalize_chat_link_reference,
)
from config import cosmos_chat_links_container
from content_screening.access import strict_source_authority
from content_screening.contracts import (
    DocumentHeldError,
    ScreeningConflictError,
    SourceAuthorityUnavailableError,
    SourceAuthorityUnverifiedError,
)
from cosmos_document_utils import normalize_cosmos_document
from document_source_selection import (
    DocumentSourceSelectionError,
    normalize_document_source_selection,
)
from functions_agent_catalog import (
    build_accessible_agent_catalog,
    build_agent_catalog_key,
    is_chat_agent_allowed_by_governance,
)
from functions_appinsights import log_event
from functions_chat_model_catalog import build_chat_model_catalog
from functions_document_source_discovery import admit_document_source_selection, source_catalog
from functions_group import (
    find_group_by_id,
    get_user_groups,
    get_user_role_in_group,
    search_all_groups,
)
from functions_model_capabilities import REASONING_EFFORTS
from functions_public_workspaces import (
    find_public_workspace_by_id,
    get_user_role_in_public_workspace,
)
from functions_settings import get_settings, get_user_settings


# Version 2 adds the owner (personal, group, public or global), links without a workspace,
# the audience hint and the creator's display name. Version 1 records stay readable: they
# belong to their creator's personal links.
CHAT_LINK_SCHEMA_VERSION = 2
CHAT_LINK_READABLE_SCHEMA_VERSIONS = (1, 2)
CHAT_LINK_RECORD_TYPE = "workspace_chat_link"
CHAT_LINK_MAX_DOCUMENTS = 500
CHAT_LINK_LIST_DEFAULT_PAGE_SIZE = 25
CHAT_LINK_LIST_MAX_PAGE_SIZE = 50
CHAT_LINK_COLLISION_ATTEMPTS = 5
CHAT_LINK_LIST_CONTINUATION_MAX_LENGTH = 16384
CHAT_LINK_OWNER_KINDS = ("personal", "group", "public", "global")
# Who a link can work for, worked out when it is created:
# - "creator": it uses a personal agent or model, so only its creator can open it.
# - "shared_documents": it names personal documents, so only the creator and the people
#   those documents are shared with can open it.
# - "access": anyone who already has access to everything it names.
CHAT_LINK_AUDIENCES = ("creator", "shared_documents", "access")
CHAT_LINK_DISPLAY_NAME_MAX_LENGTH = 256
CHAT_LINK_GROUP_SEARCH_LIMIT = 25


class ChatLinkError(Exception):
    """Stable, user-safe failure at the chat-link boundary."""

    def __init__(self, code, message, status_code):
        super().__init__(message)
        self.code = code
        self.public_message = message
        self.status_code = status_code


class ChatLinkValidationError(ChatLinkError):
    def __init__(self, message="Choose valid chat-link settings."):
        super().__init__("chat_link_invalid", message, 400)


class ChatLinkPermissionError(ChatLinkError):
    def __init__(self):
        super().__init__(
            "chat_link_forbidden",
            "You don't have permission to use this linked configuration.",
            403,
        )


class ChatLinkUnavailableError(ChatLinkError):
    def __init__(self):
        super().__init__(
            "chat_link_unavailable",
            "This chat link is unavailable. It may have expired, been revoked, "
            "or reference unavailable resources.",
            404,
        )


class ChatLinkConflictError(ChatLinkError):
    def __init__(self):
        super().__init__(
            "chat_link_configuration_changed",
            "The linked chat configuration changed. Resolve the link again before sending.",
            409,
        )


class ChatLinkServiceError(ChatLinkError):
    def __init__(self):
        super().__init__(
            "chat_link_service_unavailable",
            "Chat links could not be loaded. Please retry.",
            503,
        )


class ChatLinkManagerError(ChatLinkError):
    def __init__(self, message="Only this workspace's owner and admins can manage its chat links."):
        super().__init__("chat_link_manager_required", message, 403)


class ChatLinksDisabledError(ChatLinkError):
    def __init__(self):
        super().__init__("chat_links_disabled", CHAT_LINKS_DISABLED_REASON, 403)


def ensure_chat_links_enabled(settings):
    """Refuse every user-facing chat-link operation while the feature is switched off."""
    if not chat_links_enabled(settings):
        raise ChatLinksDisabledError()


def utc_now():
    """Return a timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


def iso_utc(value):
    """Serialize a UTC datetime with the stable app representation."""
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_utc(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def normalize_chat_link_lifetime(value):
    """Validate a client-selected lifetime, including no expiry."""
    if value is None:
        return None
    if type(value) is not int or value not in CHAT_LINK_LIFETIME_DAYS:
        raise ChatLinkValidationError(
            "Choose a valid chat-link lifetime: 7 days, 30 days, 90 days, 1 year, or never."
        )
    return value


def _normalize_routing(value):
    if type(value) is not dict or set(value) != {"kind", "selection_key"}:
        raise ChatLinkValidationError("Choose exactly one agent or model.")
    kind = value.get("kind")
    selection_key = value.get("selection_key")
    if kind not in {"agent", "model"}:
        raise ChatLinkValidationError("Choose exactly one agent or model.")
    if not isinstance(selection_key, str) or not selection_key.strip() or len(selection_key.strip()) > 512:
        raise ChatLinkValidationError("Choose a valid agent or model.")
    return {"kind": kind, "selection_key": selection_key.strip()}


def _normalize_workspace(value):
    if type(value) is not dict:
        raise ChatLinkValidationError("Choose one workspace.")
    kind = value.get("kind")
    if kind == "personal" and set(value) == {"kind"}:
        return {"kind": "personal"}
    if kind in {"group", "public"} and set(value) == {"kind", "id"}:
        workspace_id = value.get("id")
        if not isinstance(workspace_id, str) or not workspace_id.strip() or len(workspace_id.strip()) > 512:
            raise ChatLinkValidationError("Choose one workspace.")
        return {"kind": kind, "id": workspace_id.strip()}
    raise ChatLinkValidationError("Choose one workspace.")


def normalize_chat_link_reasoning_effort(value):
    """Return one supported provider reasoning value, or model/agent default."""
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ChatLinkValidationError("Choose a valid reasoning effort.")
    normalized = value.strip().lower()
    if normalized not in REASONING_EFFORTS:
        raise ChatLinkValidationError("Choose a valid reasoning effort.")
    return normalized


def normalize_chat_link_configuration(value):
    """Return the strict server-owned subset of a creation payload."""
    if type(value) is not dict:
        raise ChatLinkValidationError()
    expected = {"routing", "workspace", "document_source_selection", "lifetime_days"}
    allowed = expected | {"reasoning_effort"}
    if not expected.issubset(value) or not set(value).issubset(allowed):
        raise ChatLinkValidationError()

    routing = _normalize_routing(value["routing"])
    lifetime_days = normalize_chat_link_lifetime(value["lifetime_days"])
    reasoning_effort = normalize_chat_link_reasoning_effort(
        value.get("reasoning_effort")
    )
    if routing["kind"] == "agent" and reasoning_effort is not None:
        raise ChatLinkValidationError(
            "Agents use their own configured reasoning effort."
        )

    # A link may name no workspace at all: it then opens a chat with only the agent or
    # model chosen. The workspace and its documents are named together or not at all.
    if value["workspace"] is None or value["document_source_selection"] is None:
        if value["workspace"] is not None or value["document_source_selection"] is not None:
            raise ChatLinkValidationError(
                "Choose a workspace and its documents together, or neither."
            )
        return {
            "routing": routing,
            "workspace": None,
            "document_source_selection": None,
            "lifetime_days": lifetime_days,
            "reasoning_effort": reasoning_effort,
        }

    workspace = _normalize_workspace(value["workspace"])
    try:
        document_selection = normalize_document_source_selection(
            value["document_source_selection"]
        )
    except DocumentSourceSelectionError as error:
        raise ChatLinkValidationError(error.public_message) from error

    if (
        not document_selection
        or document_selection["mode"] != "selected"
        or not document_selection["sources"]
    ):
        raise ChatLinkValidationError(
            "Choose one workspace or one or more explicit documents."
        )
    if len(document_selection["sources"]) > CHAT_LINK_MAX_DOCUMENTS:
        raise ChatLinkValidationError(
            f"Chat links support up to {CHAT_LINK_MAX_DOCUMENTS} selected documents."
        )
    source_kinds = {source.get("kind") for source in document_selection["sources"]}
    if source_kinds not in ({"document"}, {"workspace"}):
        raise ChatLinkValidationError(
            "Choose one workspace or explicit documents from that workspace."
        )
    if source_kinds == {"workspace"} and len(document_selection["sources"]) != 1:
        raise ChatLinkValidationError("Choose only one workspace.")
    for source in document_selection["sources"]:
        if source.get("scope") != workspace:
            raise ChatLinkValidationError(
                "Every linked source must belong to the selected workspace."
            )

    return {
        "routing": routing,
        "workspace": workspace,
        "document_source_selection": document_selection,
        "lifetime_days": lifetime_days,
        "reasoning_effort": reasoning_effort,
    }


def _normalize_owner_id(value):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 512:
        raise ChatLinkValidationError("Choose who owns this link.")
    return value.strip()


def normalize_chat_link_owner_request(value, user_id):
    """Return the stored owner for a creation or listing request.

    A request names a personal owner as ``{"kind": "personal"}`` (or not at all) and always
    means the caller's own links; the caller's id is filled in here, never taken from the
    request. Group and public owners name their workspace, and a global owner names nothing.
    """
    if value is None:
        value = {"kind": "personal"}
    if type(value) is not dict:
        raise ChatLinkValidationError("Choose who owns this link.")
    kind = value.get("kind")
    if kind == "personal" and set(value) <= {"kind", "id"}:
        if "id" in value and value.get("id") != user_id:
            raise ChatLinkManagerError("You can only manage your own personal links.")
        return {"kind": "personal", "id": _normalize_owner_id(user_id)}
    if kind in ("group", "public") and set(value) == {"kind", "id"}:
        return {"kind": kind, "id": _normalize_owner_id(value.get("id"))}
    if kind == "global" and set(value) == {"kind"}:
        return {"kind": "global"}
    raise ChatLinkValidationError("Choose who owns this link.")


def _normalize_stored_owner(record, creator_id):
    """Read a stored owner, treating a version 1 record as its creator's personal link."""
    if record.get("schema_version") == 1:
        return {"kind": "personal", "id": creator_id}
    owner = record.get("owner")
    if type(owner) is not dict:
        raise ChatLinkUnavailableError()
    kind = owner.get("kind")
    if kind == "personal" and set(owner) == {"kind", "id"} and owner.get("id") == creator_id:
        return {"kind": "personal", "id": creator_id}
    if kind in ("group", "public") and set(owner) == {"kind", "id"}:
        try:
            return {"kind": kind, "id": _normalize_owner_id(owner.get("id"))}
        except ChatLinkValidationError as error:
            raise ChatLinkUnavailableError() from error
    if kind == "global" and set(owner) == {"kind"}:
        return {"kind": "global"}
    raise ChatLinkUnavailableError()


def _derived_audience(record):
    """The audience of a version 1 link, which never stored one."""
    routing_scope = str(record["routing"]["selection_key"]).split(":", 1)[0].strip().lower()
    if record["routing"]["kind"] == "agent" and routing_scope == "personal":
        return "creator"
    if record["routing"]["kind"] == "model" and routing_scope == "personal":
        return "creator"
    return _document_audience(record["document_source_selection"]) or "access"


def _document_audience(selection):
    if selection and any(
        source.get("kind") == "document" and source.get("scope", {}).get("kind") == "personal"
        for source in selection["sources"]
    ):
        return "shared_documents"
    return None


def _routing_scope(kind, routing_record):
    """The scope an agent or model belongs to.

    A model from the single deployment-wide endpoint (no multi-endpoint configuration) has no
    endpoint and no scope: it belongs to everyone. Anything else that does not say which scope
    it belongs to is treated as personal, so it is never offered to a shared link.
    """
    record = routing_record if isinstance(routing_record, dict) else {}
    if kind == "model" and not record.get("endpoint_id"):
        return "global", ""
    scope_type = str(record.get("scope_type") or "personal").strip().lower()
    if scope_type == "enterprise":
        scope_type = "global"
    scope_id = record.get("scope_id")
    if scope_type == "group" and not scope_id:
        scope_id = record.get("group_id")
    return scope_type, str(scope_id or "").strip()


def _owner_allows_routing_scope(owner, scope_type, scope_id):
    """A link may use only what belongs to its owner or to everyone.

    Personal links may use anything their creator can use, as before. A group link may use
    that group's agents and models and the global ones; public and global links only global
    ones, because a public workspace has no agents or models of its own.
    """
    if owner["kind"] == "personal":
        return True
    if scope_type == "global":
        return True
    return owner["kind"] == "group" and scope_type == "group" and scope_id == owner["id"]


def _check_owner_workspace(owner, config):
    """Which workspace a link may name depends on who owns it."""
    workspace = config["workspace"]
    if workspace is None:
        return
    kind = owner["kind"]
    if kind == "personal":
        if workspace["kind"] != "personal":
            raise ChatLinkValidationError(
                "Personal links can use only your own workspace. Create links for a group "
                "or public workspace from that workspace's Links section."
            )
        return
    if kind in ("group", "public"):
        if workspace != {"kind": kind, "id": owner["id"]}:
            raise ChatLinkValidationError(
                "This workspace's links can use only this workspace's documents."
            )
        return
    if workspace["kind"] == "personal":
        raise ChatLinkValidationError(
            "Global links can use a public workspace or a whole group, not a personal workspace."
        )
    if workspace["kind"] == "group":
        sources = config["document_source_selection"]["sources"]
        if len(sources) != 1 or sources[0].get("kind") != "workspace":
            raise ChatLinkValidationError(
                "Global links can use a whole group, not individual documents in it."
            )


def authorize_chat_link_owner(user_id, owner, *, settings=None, control_center=False):
    """Confirm the caller may manage the links this owner holds, and name the owner.

    Personal links are managed by their creator, a group's or public workspace's links by its
    owner and admins, and global links only through Control Center, whose route has already
    checked the administrator capability (``control_center``).
    """
    settings = get_settings() if settings is None else settings
    kind = owner["kind"]
    if kind == "personal":
        if owner["id"] != user_id:
            raise ChatLinkManagerError("You can only manage your own personal links.")
        return {**owner, "display_name": "My workspace"}
    if kind == "global":
        if not control_center:
            raise ChatLinkManagerError("Only administrators can manage global links, in Control Center.")
        return {"kind": "global", "display_name": "Global"}
    try:
        if kind == "group":
            if not settings.get("enable_group_workspaces", False):
                raise ChatLinkManagerError()
            workspace = find_group_by_id(owner["id"])
            role = get_user_role_in_group(workspace, user_id) if workspace else None
            fallback_name = "Group"
        else:
            if not settings.get("enable_public_workspaces", False):
                raise ChatLinkManagerError()
            workspace = find_public_workspace_by_id(owner["id"])
            role = get_user_role_in_public_workspace(workspace, user_id) if workspace else None
            fallback_name = "Public workspace"
    except ChatLinkError:
        raise
    except Exception as error:
        log_event(
            "[CHAT_LINKS] Could not read the workspace that owns a chat link.",
            extra={"error_type": type(error).__name__, "owner_kind": kind},
            level=logging.WARNING,
        )
        raise ChatLinkServiceError() from error
    if not workspace or role not in CHAT_LINK_WORKSPACE_MANAGER_ROLES:
        raise ChatLinkManagerError()
    return {**owner, "display_name": str(workspace.get("name") or fallback_name)}


def _normalize_record(record):
    if not isinstance(record, dict):
        raise ChatLinkUnavailableError()
    if (
        record.get("record_type") != CHAT_LINK_RECORD_TYPE
        or type(record.get("schema_version")) is not int
        or record.get("schema_version") not in CHAT_LINK_READABLE_SCHEMA_VERSIONS
    ):
        raise ChatLinkUnavailableError()
    schema_version = record["schema_version"]

    reference = normalize_chat_link_reference(record.get("id"))
    creator_id = record.get("created_by_user_id")
    created_at = _parse_utc(record.get("created_at"))
    expires_at = _parse_utc(record.get("expires_at")) if record.get("expires_at") else None
    if (
        not reference
        or not isinstance(creator_id, str)
        or not creator_id.strip()
        or not created_at
        or (record.get("expires_at") and not expires_at)
    ):
        raise ChatLinkUnavailableError()

    try:
        lifetime_days = normalize_chat_link_lifetime(record.get("lifetime_days"))
        config = normalize_chat_link_configuration({
            "routing": record.get("routing"),
            "workspace": record.get("workspace"),
            "document_source_selection": record.get("document_source_selection"),
            "lifetime_days": lifetime_days,
            "reasoning_effort": record.get("reasoning_effort"),
        })
    except ChatLinkValidationError as error:
        raise ChatLinkUnavailableError() from error
    # Only version 2 may leave out the workspace; version 1 always named one.
    if schema_version == 1 and config["workspace"] is None:
        raise ChatLinkUnavailableError()

    if lifetime_days is None and record.get("expires_at") is not None:
        raise ChatLinkUnavailableError()
    if lifetime_days is not None and (
        expires_at is None or type(record.get("ttl")) is not int or record["ttl"] <= 0
    ):
        raise ChatLinkUnavailableError()

    owner = _normalize_stored_owner(record, creator_id)
    if schema_version == 1:
        audience = None
        display_name = None
    else:
        audience = record.get("audience")
        if audience not in CHAT_LINK_AUDIENCES:
            raise ChatLinkUnavailableError()
        display_name = record.get("created_by_display_name")
        if display_name is not None and (
            not isinstance(display_name, str)
            or len(display_name) > CHAT_LINK_DISPLAY_NAME_MAX_LENGTH
        ):
            raise ChatLinkUnavailableError()

    normalized = {
        "id": reference,
        "record_type": CHAT_LINK_RECORD_TYPE,
        "schema_version": schema_version,
        "created_by_user_id": creator_id,
        "created_by_display_name": display_name or None,
        "created_at": iso_utc(created_at),
        "expires_at": iso_utc(expires_at) if expires_at else None,
        "lifetime_days": lifetime_days,
        "owner": owner,
        "_reasoning_effort_bound": "reasoning_effort" in record,
        **config,
    }
    normalized["audience"] = audience or _derived_audience(normalized)
    if expires_at:
        normalized["ttl"] = int(record["ttl"])
    return normalized


def _read_record(reference, container=None):
    normalized_reference = normalize_chat_link_reference(reference)
    if not normalized_reference:
        raise ChatLinkUnavailableError()
    target = container or cosmos_chat_links_container
    try:
        response = target.read_item(
            item=normalized_reference,
            partition_key=normalized_reference,
        )
    except CosmosResourceNotFoundError as error:
        raise ChatLinkUnavailableError() from error
    except Exception as error:
        log_event(
            "[CHAT_LINKS] Could not read a chat link.",
            extra={"error_type": type(error).__name__},
            level=logging.WARNING,
        )
        raise ChatLinkServiceError() from error
    try:
        return _normalize_record(normalize_cosmos_document(response))
    except ChatLinkError:
        raise
    except Exception as error:
        log_event(
            "[CHAT_LINKS] A stored chat link failed strict normalization.",
            extra={"error_type": type(error).__name__},
            level=logging.ERROR,
        )
        raise ChatLinkUnavailableError() from error


def _record_is_expired(record, now=None):
    expires_at = _parse_utc(record.get("expires_at"))
    return bool(expires_at and expires_at <= (now or utc_now()))


def _safe_agent_projection(agent):
    return {
        "id": str(agent.get("id") or ""),
        "selection_key": str(agent.get("catalog_key") or ""),
        "display_name": str(agent.get("display_name") or agent.get("name") or "Agent"),
        "scope_type": str(agent.get("scope_type") or "personal"),
        "scope_id": agent.get("scope_id"),
    }


def _safe_model_projection(model):
    return {
        "selection_key": str(model.get("selection_key") or ""),
        "display_name": str(
            model.get("display_name")
            or model.get("request_model")
            or model.get("deployment_name")
            or "Model"
        ),
        "scope_type": str(model.get("scope_type") or "global"),
        "scope_id": model.get("scope_id"),
    }


def _agent_allows_workspace(agent):
    """An agent with its own assigned knowledge may refuse the user's workspace documents."""
    assigned_knowledge = agent.get("assigned_knowledge")
    return not (
        isinstance(assigned_knowledge, dict)
        and assigned_knowledge.get("enabled") is True
        and assigned_knowledge.get("allow_user_workspace_context") is not True
    )


def _usable_agents(user_id, settings):
    """The agents this user may run in chat, after governance."""
    return [
        agent
        for agent in build_accessible_agent_catalog(user_id, settings=settings)
        if is_chat_agent_allowed_by_governance(
            user_id,
            agent,
            str(agent.get("scope_type") or "personal").strip().lower(),
        )
    ]


def _resolve_agent(user_id, routing, settings, *, with_workspace=True):
    candidates = build_accessible_agent_catalog(user_id, settings=settings)
    agent = next(
        (
            item
            for item in candidates
            if str(item.get("catalog_key") or "") == routing["selection_key"]
        ),
        None,
    )
    if not agent:
        raise ChatLinkPermissionError()
    scope_type = str(agent.get("scope_type") or "personal").strip().lower()
    if not is_chat_agent_allowed_by_governance(user_id, agent, scope_type):
        raise ChatLinkPermissionError()
    if with_workspace and not _agent_allows_workspace(agent):
        raise ChatLinkUnavailableError()
    return agent, _safe_agent_projection(agent)


def _model_catalog(user_id, settings):
    user_settings = get_user_settings(user_id) or {}
    user_settings_dict = (
        user_settings.get("settings", {}) if isinstance(user_settings, dict) else {}
    )
    user_groups = get_user_groups(user_id) or []
    return build_chat_model_catalog(
        user_id=user_id,
        settings=settings,
        user_settings_dict=user_settings_dict,
        user_groups_raw=user_groups,
    )


def _resolve_model(user_id, routing, settings):
    models = _model_catalog(user_id, settings)
    model = next(
        (
            item
            for item in models
            if str(item.get("selection_key") or "") == routing["selection_key"]
        ),
        None,
    )
    if not model:
        raise ChatLinkPermissionError()
    return model, _safe_model_projection(model)


def _resolve_workspace(user_id, workspace, document_selection, settings):
    try:
        catalog = source_catalog(user_id, settings)
    except Exception as error:
        log_event(
            "[CHAT_LINKS] Could not load workspaces for a chat link.",
            extra={"error_type": type(error).__name__},
            level=logging.WARNING,
        )
        raise ChatLinkServiceError() from error

    workspace_entry = next(
        (
            item
            for item in catalog
            if item.get("kind") == workspace["kind"]
            and item.get("id") == workspace.get("id")
        ),
        None,
    )
    if not workspace_entry:
        if workspace["kind"] == "personal":
            raise ChatLinkUnavailableError()
        raise ChatLinkPermissionError()

    try:
        with strict_source_authority():
            admitted_selection, _sources = admit_document_source_selection(
                document_selection,
                user_id,
                settings=settings,
            )
    except PermissionError as error:
        raise ChatLinkPermissionError() from error
    except (
        DocumentHeldError,
        ScreeningConflictError,
        LookupError,
    ) as error:
        raise ChatLinkUnavailableError() from error
    except (
        SourceAuthorityUnavailableError,
        SourceAuthorityUnverifiedError,
    ) as error:
        raise ChatLinkServiceError() from error
    except DocumentSourceSelectionError as error:
        raise ChatLinkUnavailableError() from error
    except Exception as error:
        log_event(
            "[CHAT_LINKS] Document authorization for a chat link failed.",
            extra={"error_type": type(error).__name__},
            level=logging.WARNING,
        )
        raise ChatLinkServiceError() from error

    if admitted_selection != document_selection:
        raise ChatLinkConflictError()
    return {
        **workspace,
        "display_name": str(workspace_entry.get("name") or "Workspace"),
    }


def _resolve_global_group_workspace(workspace, settings):
    """Name a whole group for a global link without requiring the administrator to be in it.

    Control Center already lists every group to its administrators, so naming one discloses
    nothing new. The link still grants nothing: everyone who opens it is checked for
    membership like any other link. Individual documents are refused earlier, because the
    administrator cannot see them.
    """
    if not settings.get("enable_group_workspaces", False):
        raise ChatLinkValidationError("Group workspaces are turned off in this deployment.")
    try:
        group = find_group_by_id(workspace["id"])
    except Exception as error:
        log_event(
            "[CHAT_LINKS] Could not read the group a global chat link names.",
            extra={"error_type": type(error).__name__},
            level=logging.WARNING,
        )
        raise ChatLinkServiceError() from error
    if not group:
        raise ChatLinkValidationError("That group no longer exists.")
    return {**workspace, "display_name": str(group.get("name") or "Group")}


def resolve_chat_link_configuration(user_id, config, *, settings=None, creator_owner=None):
    """Reauthorize one normalized configuration and return server-owned resolution data.

    ``creator_owner`` is passed only while a link is being created. It lets an administrator
    name a whole group in a global link without being a member; everyone who later opens the
    link is resolved without it, so they must be members themselves.
    """
    if (
        not isinstance(user_id, str)
        or not user_id.strip()
        or len(user_id.strip()) > 512
    ):
        raise ChatLinkPermissionError()
    user_id = user_id.strip()
    settings = get_settings() if settings is None else settings
    routing = config["routing"]
    try:
        if routing["kind"] == "agent":
            routing_record, routing_projection = _resolve_agent(
                user_id,
                routing,
                settings,
                with_workspace=config["workspace"] is not None,
            )
        else:
            routing_record, routing_projection = _resolve_model(
                user_id, routing, settings
            )
            reasoning_effort = config["reasoning_effort"]
            reasoning_policy = (
                routing_record.get("reasoning_capabilities")
                if isinstance(routing_record, dict)
                else None
            )
            supported_efforts = (
                reasoning_policy.get("efforts")
                if isinstance(reasoning_policy, dict)
                and reasoning_policy.get("status") == "supported"
                else []
            )
            if (
                reasoning_effort is not None
                and reasoning_effort not in (supported_efforts or [])
            ):
                raise ChatLinkValidationError(
                    "The selected reasoning effort is not available for this model."
                )
        if config["workspace"] is None:
            workspace = None
        elif (
            creator_owner is not None
            and creator_owner["kind"] == "global"
            and config["workspace"]["kind"] == "group"
        ):
            workspace = _resolve_global_group_workspace(config["workspace"], settings)
        else:
            workspace = _resolve_workspace(
                user_id,
                config["workspace"],
                config["document_source_selection"],
                settings,
            )
    except ChatLinkError:
        raise
    except Exception as error:
        log_event(
            "[CHAT_LINKS] Chat link authorization failed.",
            extra={"error_type": type(error).__name__},
            level=logging.WARNING,
        )
        raise ChatLinkServiceError() from error
    return {
        "routing": {"kind": routing["kind"], **routing_projection},
        "routing_record": routing_record,
        "workspace": workspace,
    }


def _resolved_projection(record, resolution):
    return {
        **_shared_projection(record),
        "routing": deepcopy(resolution["routing"]),
        "workspace": deepcopy(resolution["workspace"]),
        "document_source_selection": deepcopy(
            record["document_source_selection"]
        ),
        "reasoning_effort_bound": record.get("_reasoning_effort_bound", False),
    }


def _document_summary(record):
    """How many documents a link names: none, a whole workspace, or a count."""
    selection = record["document_source_selection"]
    if not selection:
        return {"document_count": 0, "all_documents": False}
    all_documents = any(source.get("kind") == "workspace" for source in selection["sources"])
    return {
        "document_count": None if all_documents else len(selection["sources"]),
        "all_documents": all_documents,
    }


def _owner_projection(owner):
    return {key: owner[key] for key in ("kind", "id") if key in owner}


def _shared_projection(record):
    return {
        "reference": record["id"],
        "path": f"/l/{record['id']}",
        "created_at": record["created_at"],
        "expires_at": record["expires_at"],
        "lifetime_days": record["lifetime_days"],
        "owner": _owner_projection(record["owner"]),
        "audience": record["audience"],
        "created_by_display_name": record.get("created_by_display_name"),
        "reasoning_effort": record["reasoning_effort"],
        **_document_summary(record),
    }


def resolve_chat_link(reference, user_id, *, settings=None, container=None, now=None):
    """Point-read and fully reauthorize a link for the current user."""
    settings = get_settings() if settings is None else settings
    ensure_chat_links_enabled(settings)
    record = _read_record(reference, container=container)
    if _record_is_expired(record, now=now):
        raise ChatLinkUnavailableError()
    try:
        resolution = resolve_chat_link_configuration(
            user_id,
            record,
            settings=settings,
        )
    except ChatLinkValidationError as error:
        raise ChatLinkUnavailableError() from error
    return {
        "record": record,
        "routing_record": resolution["routing_record"],
        "projection": _resolved_projection(record, resolution),
    }


def _link_audience(config, routing_record):
    scope_type, _scope_id = _routing_scope(config["routing"]["kind"], routing_record)
    if scope_type == "personal":
        return "creator"
    return _document_audience(config["document_source_selection"]) or "access"


def _normalize_display_name(value):
    if not isinstance(value, str):
        return None
    name = value.strip()[:CHAT_LINK_DISPLAY_NAME_MAX_LENGTH]
    return name or None


def create_chat_link(
    user_id,
    payload,
    *,
    owner=None,
    control_center=False,
    creator_display_name=None,
    settings=None,
    container=None,
    now=None,
):
    """Validate, authorize, and atomically persist an immutable chat link.

    ``owner`` is the stored owner (see ``normalize_chat_link_owner_request``); omitted, the
    link is the creator's personal link. ``control_center`` is set only by the Control Center
    route, which has already checked the administrator capability a global link needs.
    """
    if (
        not isinstance(user_id, str)
        or not user_id.strip()
        or len(user_id.strip()) > 512
    ):
        raise ChatLinkPermissionError()
    user_id = user_id.strip()
    settings = get_settings() if settings is None else settings
    ensure_chat_links_enabled(settings)
    owner = owner or {"kind": "personal", "id": user_id}
    if owner["kind"] == "personal" and owner.get("id") != user_id:
        raise ChatLinkManagerError("You can only manage your own personal links.")
    config = normalize_chat_link_configuration(payload)
    authorize_chat_link_owner(
        user_id, owner, settings=settings, control_center=control_center,
    )
    _check_owner_workspace(owner, config)
    resolution = resolve_chat_link_configuration(
        user_id, config, settings=settings, creator_owner=owner,
    )
    scope_type, scope_id = _routing_scope(
        config["routing"]["kind"], resolution["routing_record"],
    )
    if not _owner_allows_routing_scope(owner, scope_type, scope_id):
        raise ChatLinkValidationError(
            "This link can use only agents and models that belong to this workspace or to everyone."
        )
    audience = _link_audience(config, resolution["routing_record"])
    display_name = _normalize_display_name(creator_display_name)
    created_at = now or utc_now()
    expires_at = (
        created_at + timedelta(days=config["lifetime_days"])
        if config["lifetime_days"] is not None
        else None
    )
    target = container or cosmos_chat_links_container

    for _attempt in range(CHAT_LINK_COLLISION_ATTEMPTS):
        reference = secrets.token_urlsafe(16)
        normalized_reference = normalize_chat_link_reference(reference)
        if not normalized_reference:
            continue
        record = {
            "id": normalized_reference,
            "record_type": CHAT_LINK_RECORD_TYPE,
            "schema_version": CHAT_LINK_SCHEMA_VERSION,
            "created_by_user_id": user_id,
            "created_by_display_name": display_name,
            "owner": deepcopy(owner),
            "audience": audience,
            "created_at": iso_utc(created_at),
            "expires_at": iso_utc(expires_at) if expires_at else None,
            "lifetime_days": config["lifetime_days"],
            "reasoning_effort": config["reasoning_effort"],
            "routing": deepcopy(config["routing"]),
            "workspace": deepcopy(config["workspace"]),
            "document_source_selection": deepcopy(
                config["document_source_selection"]
            ),
        }
        if expires_at:
            record["ttl"] = int((expires_at - created_at).total_seconds())
        try:
            persisted = normalize_cosmos_document(target.create_item(body=record))
            normalized = _normalize_record(persisted)
            return {
                "record": normalized,
                "projection": _resolved_projection(normalized, resolution),
            }
        except CosmosResourceExistsError:
            continue
        except Exception as error:
            log_event(
                "[CHAT_LINKS] Could not create a chat link.",
                extra={"error_type": type(error).__name__},
                level=logging.ERROR,
            )
            raise ChatLinkServiceError() from error

    log_event(
        "[CHAT_LINKS] Could not allocate a unique chat link reference.",
        level=logging.ERROR,
        extra={"attempts": CHAT_LINK_COLLISION_ATTEMPTS},
    )
    raise ChatLinkServiceError()


def _list_projection(record, *, include_creator):
    projected = {
        **_shared_projection(record),
        "routing": {
            "kind": record["routing"]["kind"],
            "selection_key": record["routing"]["selection_key"],
        },
        "workspace": deepcopy(record["workspace"]),
    }
    if include_creator:
        projected["created_by_user_id"] = record["created_by_user_id"]
    return projected


def _owner_condition(owner, parameters):
    """The query condition that selects the links one owner holds."""
    parameters.append({"name": "@owner_kind", "value": owner["kind"]})
    if owner["kind"] == "personal":
        parameters.append({"name": "@owner_id", "value": owner["id"]})
        # Version 1 links have no owner: they are their creator's personal links.
        return (
            "((IS_DEFINED(c.owner) AND c.owner.kind = @owner_kind AND c.owner.id = @owner_id)"
            " OR (NOT IS_DEFINED(c.owner) AND c.created_by_user_id = @owner_id))"
        )
    if owner["kind"] == "global":
        return "(IS_DEFINED(c.owner) AND c.owner.kind = @owner_kind)"
    parameters.append({"name": "@owner_id", "value": owner["id"]})
    return "(IS_DEFINED(c.owner) AND c.owner.kind = @owner_kind AND c.owner.id = @owner_id)"


def list_chat_links(
    *,
    owner=None,
    page_size=CHAT_LINK_LIST_DEFAULT_PAGE_SIZE,
    continuation_token=None,
    container=None,
    now=None,
):
    """List the active links one owner holds or, when ``owner`` is omitted, every link.

    The caller authorizes the owner first (``authorize_chat_link_owner``); listing every link
    is the Control Center inventory, whose route checks the administrator capability.
    """
    if type(page_size) is not int:
        raise ChatLinkValidationError("Choose a valid page size.")
    if page_size < 1 or page_size > CHAT_LINK_LIST_MAX_PAGE_SIZE:
        raise ChatLinkValidationError(
            f"Choose a page size from 1 to {CHAT_LINK_LIST_MAX_PAGE_SIZE}."
        )
    if continuation_token not in (None, ""):
        if (
            not isinstance(continuation_token, str)
            or len(continuation_token) > CHAT_LINK_LIST_CONTINUATION_MAX_LENGTH
        ):
            raise ChatLinkValidationError("Choose a valid continuation token.")
    elif continuation_token == "":
        continuation_token = None

    parameters = [{"name": "@now", "value": iso_utc(now or utc_now())}]
    conditions = [
        "c.record_type = @record_type",
        "ARRAY_CONTAINS(@schema_versions, c.schema_version)",
        "(NOT IS_DEFINED(c.expires_at) OR c.expires_at = null OR c.expires_at > @now)",
    ]
    parameters.extend([
        {"name": "@record_type", "value": CHAT_LINK_RECORD_TYPE},
        {"name": "@schema_versions", "value": list(CHAT_LINK_READABLE_SCHEMA_VERSIONS)},
    ])
    if owner is not None:
        if type(owner) is not dict or owner.get("kind") not in CHAT_LINK_OWNER_KINDS:
            raise ChatLinkValidationError("Choose a valid owner.")
        conditions.append(_owner_condition(owner, parameters))
    query = f"SELECT * FROM c WHERE {' AND '.join(conditions)} ORDER BY c.created_at DESC"
    target = container or cosmos_chat_links_container
    try:
        query_iterable = target.query_items(
            query=query,
            parameters=parameters,
            enable_cross_partition_query=True,
            max_item_count=page_size,
        )
        pages = query_iterable.by_page(continuation_token=continuation_token)
        page = next(pages, [])
        next_token = getattr(pages, "continuation_token", None)
        records = [
            _normalize_record(normalize_cosmos_document(item))
            for item in page
        ]
    except ChatLinkError:
        raise
    except Exception as error:
        log_event(
            "[CHAT_LINKS] Could not list chat links.",
            extra={"error_type": type(error).__name__},
            level=logging.WARNING,
        )
        raise ChatLinkServiceError() from error
    return {
        "links": [
            _list_projection(item, include_creator=owner is None)
            for item in records
            if not _record_is_expired(item, now=now)
        ],
        "continuation_token": next_token,
        "has_more": bool(next_token),
    }


def revoke_chat_link(
    reference,
    actor_user_id,
    *,
    allow_admin=False,
    container=None,
    settings=None,
):
    """Hard-delete a link when the caller manages its owner or has the Control Center path.

    A personal link is revoked by its creator, a group's or public workspace's link by that
    workspace's owner and admins, and a global link only through Control Center
    (``allow_admin``). Anyone else is told the link is unavailable, so a revoke attempt does
    not reveal that a reference exists.
    """
    record = _read_record(reference, container=container)
    if not allow_admin:
        owner = record["owner"]
        if owner["kind"] == "personal":
            if record["created_by_user_id"] != actor_user_id:
                raise ChatLinkUnavailableError()
        elif owner["kind"] == "global":
            raise ChatLinkUnavailableError()
        else:
            try:
                authorize_chat_link_owner(actor_user_id, owner, settings=settings)
            except ChatLinkServiceError:
                raise
            except ChatLinkError as error:
                raise ChatLinkUnavailableError() from error
    target = container or cosmos_chat_links_container
    try:
        target.delete_item(
            item=record["id"],
            partition_key=record["id"],
        )
    except CosmosResourceNotFoundError as error:
        raise ChatLinkUnavailableError() from error
    except Exception as error:
        log_event(
            "[CHAT_LINKS] Could not revoke a chat link.",
            extra={"error_type": type(error).__name__},
            level=logging.WARNING,
        )
        raise ChatLinkServiceError() from error
    return None


def _reasoning_options(model):
    policy = model.get("reasoning_capabilities") if isinstance(model, dict) else None
    if not isinstance(policy, dict) or policy.get("status") != "supported":
        return {"reasoning_efforts": [], "default_reasoning_effort": None}
    efforts = [
        str(effort) for effort in (policy.get("efforts") or [])
        if isinstance(effort, str) and effort in REASONING_EFFORTS
    ]
    default = policy.get("default_effort")
    return {
        "reasoning_efforts": efforts,
        "default_reasoning_effort": default if default in efforts else None,
    }


def _builder_workspaces(user_id, owner, settings):
    """The workspaces a new link for this owner may name, and whether documents can be picked."""
    kind = owner["kind"]
    if kind == "personal":
        if not settings.get("enable_user_workspace", True):
            return []
        return [{"kind": "personal", "display_name": "My workspace", "documents": True}]
    if kind in ("group", "public"):
        return [{
            "kind": kind,
            "id": owner["id"],
            "display_name": owner.get("display_name") or kind.title(),
            "documents": True,
        }]
    # Global: every public workspace the administrator can see, with its documents. Groups
    # are found by name through ``search_chat_link_groups`` and are always whole groups.
    if not settings.get("enable_public_workspaces", False):
        return []
    try:
        catalog = source_catalog(user_id, settings)
    except Exception as error:
        log_event(
            "[CHAT_LINKS] Could not load public workspaces for a global chat link.",
            extra={"error_type": type(error).__name__},
            level=logging.WARNING,
        )
        raise ChatLinkServiceError() from error
    return [
        {
            "kind": "public",
            "id": item["id"],
            "display_name": str(item.get("name") or "Public workspace"),
            "documents": True,
        }
        for item in catalog
        if item.get("kind") == "public" and item.get("id")
    ]


def chat_link_builder_options(user_id, owner, *, settings=None, control_center=False):
    """Everything a new link for this owner may use, decided here rather than in each client.

    The same rules ``create_chat_link`` enforces decide what is offered, so the builder never
    shows a choice the server would refuse.
    """
    settings = get_settings() if settings is None else settings
    ensure_chat_links_enabled(settings)
    named_owner = authorize_chat_link_owner(
        user_id, owner, settings=settings, control_center=control_center,
    )
    try:
        agents = _usable_agents(user_id, settings)
        models = _model_catalog(user_id, settings)
    except ChatLinkError:
        raise
    except Exception as error:
        log_event(
            "[CHAT_LINKS] Could not load the agents and models for a chat link.",
            extra={"error_type": type(error).__name__},
            level=logging.WARNING,
        )
        raise ChatLinkServiceError() from error

    agent_options = []
    for agent in agents:
        scope_type, scope_id = _routing_scope("agent", agent)
        if not agent.get("catalog_key") or not _owner_allows_routing_scope(owner, scope_type, scope_id):
            continue
        agent_options.append({
            **_safe_agent_projection(agent),
            "scope_type": scope_type,
            "allows_workspace": _agent_allows_workspace(agent),
        })
    model_options = []
    for model in models:
        scope_type, scope_id = _routing_scope("model", model)
        if not model.get("selection_key") or not _owner_allows_routing_scope(owner, scope_type, scope_id):
            continue
        model_options.append({
            **_safe_model_projection(model),
            "scope_type": scope_type,
            **_reasoning_options(model),
        })
    return {
        "owner": named_owner,
        "agents": agent_options,
        "models": model_options,
        "workspaces": _builder_workspaces(user_id, named_owner, settings),
        "lifetimes": [*CHAT_LINK_LIFETIME_DAYS, None],
    }


def search_chat_link_groups(query, *, settings=None):
    """Groups a global link can name, found by name for a Control Center administrator."""
    settings = get_settings() if settings is None else settings
    ensure_chat_links_enabled(settings)
    if not settings.get("enable_group_workspaces", False):
        return []
    text = str(query or "").strip()
    if not text:
        return []
    if len(text) > 200:
        raise ChatLinkValidationError("Use a shorter group search.")
    try:
        groups = search_all_groups(text, limit=CHAT_LINK_GROUP_SEARCH_LIMIT)
    except Exception as error:
        log_event(
            "[CHAT_LINKS] Could not search groups for a global chat link.",
            extra={"error_type": type(error).__name__},
            level=logging.WARNING,
        )
        raise ChatLinkServiceError() from error
    return [
        {"kind": "group", "id": str(group["id"]), "display_name": str(group.get("name") or "Group"), "documents": False}
        for group in groups
        if isinstance(group, dict) and group.get("id")
    ]


def _normalized_model_request(model):
    return {
        "model_deployment": str(
            model.get("deployment_name")
            or model.get("request_model")
            or model.get("model_id")
            or ""
        ).strip(),
        "model_id": str(model.get("model_id") or "").strip(),
        "model_endpoint_id": str(model.get("endpoint_id") or "").strip(),
        "model_provider": str(model.get("provider") or "").strip(),
        "model_scope_type": str(model.get("scope_type") or "").strip(),
        "model_scope_id": str(model.get("scope_id") or "").strip(),
    }


def authorize_chat_link_request(data, user_id, *, settings=None, container=None):
    """Reauthorize and bind a request to the exact link it claims to carry."""
    if not isinstance(data, dict) or "chat_link_reference" not in data:
        return None
    reference = normalize_chat_link_reference(data.get("chat_link_reference"))
    if not reference:
        raise ChatLinkValidationError("The chat link reference is invalid.")

    resolution = resolve_chat_link(
        reference,
        user_id,
        settings=settings,
        container=container,
    )
    record = resolution["record"]
    try:
        request_selection = normalize_document_source_selection(
            data.get("document_source_selection")
        )
    except DocumentSourceSelectionError as error:
        raise ChatLinkConflictError() from error
    if request_selection != record["document_source_selection"]:
        raise ChatLinkConflictError()
    if (
        record.get("_reasoning_effort_bound", False)
        and record["routing"]["kind"] == "model"
    ):
        try:
            request_reasoning = normalize_chat_link_reasoning_effort(
                data.get("reasoning_effort")
            )
        except ChatLinkValidationError as error:
            raise ChatLinkConflictError() from error
        if request_reasoning != record["reasoning_effort"]:
            raise ChatLinkConflictError()

    if record["routing"]["kind"] == "agent":
        request_agent = data.get("agent_info")
        if not isinstance(request_agent, dict):
            raise ChatLinkConflictError()
        request_key = str(request_agent.get("catalog_key") or "").strip()
        derived_key = build_agent_catalog_key(request_agent)
        routing_record = resolution["routing_record"]
        identity_matches = (
            str(request_agent.get("id") or "").strip()
            == str(routing_record.get("id") or "").strip()
            and bool(request_agent.get("is_global")) == bool(routing_record.get("is_global"))
            and bool(request_agent.get("is_group")) == bool(routing_record.get("is_group"))
            and str(request_agent.get("group_id") or "").strip()
            == str(routing_record.get("group_id") or "").strip()
        )
        if (
            request_key != record["routing"]["selection_key"]
            and derived_key != record["routing"]["selection_key"]
            and not identity_matches
        ):
            raise ChatLinkConflictError()
    else:
        if isinstance(data.get("agent_info"), dict) and data.get("agent_info"):
            raise ChatLinkConflictError()
        expected = _normalized_model_request(resolution["routing_record"])
        if expected["model_endpoint_id"]:
            compared_fields = expected
            for key, expected_value in compared_fields.items():
                if str(data.get(key) or "").strip() != expected_value:
                    raise ChatLinkConflictError()
        else:
            requested_deployment = str(
                data.get("model_deployment") or data.get("model_id") or ""
            ).strip()
            if requested_deployment != expected["model_deployment"]:
                raise ChatLinkConflictError()
    return resolution
