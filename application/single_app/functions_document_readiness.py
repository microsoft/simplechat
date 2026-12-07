# functions_document_readiness.py
"""Decide whether workspace documents can be used, and say what is missing when they cannot.

Documents need four things at once: a workspace to hold them, Azure AI Search to index them,
an embedding model to vectorize them, and Document Intelligence to read them. The workspace
switches default to on, so a deployment without the other three used to offer Documents in chat
and accept workspace uploads that could never be indexed.

Every surface that offers documents -- the chat Documents control, workspace uploads, chat
attachments copied into a workspace, orchestration's document search -- reads the one answer
built here. Each requirement is reported on its own, with what to do about it, in the same shape
as ``build_dashboard_chat_readiness``, so the admin settings page can show the whole checklist.

This is a pure function of the settings: no network probe and no secret leaves it. Keys are
checked for presence only.
"""

import functools
import logging
from typing import Any, Dict, List, Mapping

from functions_appinsights import log_event


# V2 /admin/settings/<section> paths the remedies link to.
DOCUMENT_READINESS_SETTINGS_LINKS = {
    "workspaces": "/admin/settings/personal-workspaces-section",
    "ai_search": "/admin/settings/azure-ai-search-section",
    "embeddings": "/admin/settings/embeddings-config",
    "document_intelligence": "/admin/settings/document-intelligence-section",
}

WORKSPACE_SWITCHES = ("enable_user_workspace", "enable_group_workspaces", "enable_public_workspaces")

# Sections whose admin cards show the readiness checklist, keyed by the requirement each owns.
DOCUMENT_READINESS_SECTIONS = {
    "personal-workspaces-section": "workspaces",
    "group-workspaces-section": "workspaces",
    "public-workspaces-section": "workspaces",
    "azure-ai-search-section": "ai_search",
    "embeddings-config": "embeddings",
    "document-intelligence-section": "document_intelligence",
}


def _text(settings: Mapping[str, Any], key: str) -> str:
    value = settings.get(key)
    return value.strip() if isinstance(value, str) else ""


def _service_configured(settings, *, apim_switch, endpoint, key, auth_type, apim_endpoint, apim_key):
    """Endpoint plus credential, by the same rule config.py uses to build the client."""
    if settings.get(apim_switch):
        return bool(_text(settings, apim_endpoint) and _text(settings, apim_key))
    if not _text(settings, endpoint):
        return False
    if settings.get(auth_type) == "managed_identity":
        return True
    return bool(_text(settings, key))


def ai_search_configured(settings: Mapping[str, Any]) -> bool:
    return _service_configured(
        settings,
        apim_switch="enable_ai_search_apim",
        endpoint="azure_ai_search_endpoint",
        key="azure_ai_search_key",
        auth_type="azure_ai_search_authentication_type",
        apim_endpoint="azure_apim_ai_search_endpoint",
        apim_key="azure_apim_ai_search_subscription_key",
    )


def document_intelligence_configured(settings: Mapping[str, Any]) -> bool:
    return _service_configured(
        settings,
        apim_switch="enable_document_intelligence_apim",
        endpoint="azure_document_intelligence_endpoint",
        key="azure_document_intelligence_key",
        auth_type="azure_document_intelligence_authentication_type",
        apim_endpoint="azure_apim_document_intelligence_endpoint",
        apim_key="azure_apim_document_intelligence_subscription_key",
    )


def embedding_status(settings: Mapping[str, Any]) -> Dict[str, str]:
    """The embedding model's local status; any failure to resolve it counts as unavailable."""
    try:
        from functions_embedding_compatibility import embedding_compatibility_status

        status = embedding_compatibility_status(dict(settings))
    except Exception as exc:  # A settings shape the resolver rejects is still "not configured".
        log_event(
            "[DOCUMENT_READINESS] Embedding status could not be resolved",
            extra={"error_type": type(exc).__name__},
            level=logging.WARNING,
        )
        return {"status": "unavailable", "message": "The embedding model could not be resolved."}
    if not isinstance(status, Mapping):
        return {"status": "unavailable", "message": ""}
    return {"status": str(status.get("status") or "unavailable"), "message": str(status.get("message") or "")}


def _requirement(requirement_id, label, met, *, detail, admin_remedy, reader_remedy, is_admin):
    link = DOCUMENT_READINESS_SETTINGS_LINKS[requirement_id]
    return {
        "id": requirement_id,
        "label": label,
        "met": bool(met),
        "detail": "" if met else detail,
        "remedy": "" if met else (admin_remedy if is_admin else reader_remedy),
        "settings_link": link if is_admin else None,
    }


def build_document_readiness(settings: Mapping[str, Any], *, is_admin: bool = False) -> Dict[str, Any]:
    """Return each requirement for workspace documents, whether it is met, and how to meet it.

    ``started`` is true when any one part is on or configured, which is when the admin page
    shows the checklist: someone has begun setting documents up.
    """
    settings = settings or {}
    requirements: List[Dict[str, Any]] = []

    workspaces_on = any(bool(settings.get(key)) for key in WORKSPACE_SWITCHES)
    requirements.append(_requirement(
        "workspaces",
        "A workspace is turned on",
        workspaces_on,
        detail="Documents live in a personal, group or public workspace, and none is turned on.",
        admin_remedy="Turn on Personal, Group or Public Workspaces in Admin Settings › Workspaces.",
        reader_remedy="Ask a SimpleChat administrator to turn on workspaces.",
        is_admin=is_admin,
    ))

    search_ready = ai_search_configured(settings)
    requirements.append(_requirement(
        "ai_search",
        "Azure AI Search is configured",
        search_ready,
        detail="Documents are indexed and searched in Azure AI Search, which has no endpoint or credential yet.",
        admin_remedy="Set the endpoint and authentication in Admin Settings › Knowledge › Azure AI Search.",
        reader_remedy="Ask a SimpleChat administrator to configure Azure AI Search.",
        is_admin=is_admin,
    ))

    embedding = embedding_status(settings)
    embedding_ready = embedding["status"] != "unavailable"
    requirements.append(_requirement(
        "embeddings",
        "An embedding model is configured",
        embedding_ready,
        detail=embedding["message"] or "Documents are searched by meaning, which needs an embedding model.",
        admin_remedy="Choose an embedding model in Admin Settings › Embeddings.",
        reader_remedy="Ask a SimpleChat administrator to configure an embedding model.",
        is_admin=is_admin,
    ))

    intelligence_ready = document_intelligence_configured(settings)
    requirements.append(_requirement(
        "document_intelligence",
        "Document Intelligence is configured",
        intelligence_ready,
        detail="Document Intelligence reads uploaded files, and has no endpoint or credential yet.",
        admin_remedy="Set the endpoint and authentication in Admin Settings › Knowledge › Document Intelligence.",
        reader_remedy="Ask a SimpleChat administrator to configure Document Intelligence.",
        is_admin=is_admin,
    ))

    ready = all(item["met"] for item in requirements)
    started = any(item["met"] for item in requirements)
    return {"ready": ready, "started": started, "requirements": requirements}


def documents_available(settings: Mapping[str, Any]) -> bool:
    """Whether workspace documents can be used at all."""
    return build_document_readiness(settings)["ready"]


def documents_unavailable_message(settings: Mapping[str, Any]) -> str:
    """A plain sentence naming what is missing, for a refused upload."""
    missing = [item["label"] for item in build_document_readiness(settings)["requirements"] if not item["met"]]
    if not missing:
        return ""
    return "Documents are not set up yet. Missing: " + "; ".join(missing) + "."


WORKSPACE_DOCUMENT_REQUEST_FIELDS = (
    "selected_document_id",
    "selected_document_ids",
    "tags",
    "selection_mode",
    "document_context_requested",
)


def withhold_unavailable_document_request(settings: Mapping[str, Any], data: Any) -> bool:
    """Answer a chat request without workspace documents while they cannot be searched.

    The Documents control is hidden when workspaces, AI Search, embeddings or Document
    Intelligence are missing, but an open tab or an API client can still ask for them. The
    turn is answered as an ordinary chat rather than failed; the log records why. Returns
    whether anything was withheld.
    """
    if not isinstance(data, dict) or documents_available(settings):
        return False
    requested = bool(data.get("hybrid_search")) and str(data.get("hybrid_search")).lower() != "false"
    requested = requested or any(data.get(field) for field in WORKSPACE_DOCUMENT_REQUEST_FIELDS)
    if not requested:
        return False
    data["hybrid_search"] = False
    for field in WORKSPACE_DOCUMENT_REQUEST_FIELDS:
        data.pop(field, None)
    log_event(
        "[DOCUMENT_READINESS] Chat asked for workspace documents that are not set up; answered without them.",
        level=logging.WARNING,
    )
    return True


def documents_ready_required(view):
    """Refuse a workspace document upload with 409 while documents cannot be indexed.

    Placed after the route's own ``enabled_required`` switch check, so a switched-off
    workspace keeps its existing answer and this only speaks when the switch is on but a
    service it depends on is missing.
    """

    @functools.wraps(view)
    def wrapper(*args, **kwargs):
        from flask import jsonify
        from functions_settings import get_settings

        settings = get_settings()
        message = documents_unavailable_message(settings)
        if message:
            log_event(
                "[DOCUMENT_READINESS] Workspace upload refused: documents are not set up.",
                extra={"endpoint": view.__name__},
                level=logging.WARNING,
            )
            return jsonify({"error": message, "error_code": "documents_not_ready"}), 409
        return view(*args, **kwargs)

    return wrapper
