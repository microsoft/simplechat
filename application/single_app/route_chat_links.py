# route_chat_links.py
"""User-facing API and compact navigation routes for workspace chat links."""

import logging

from flask import jsonify, make_response, redirect, request
from urllib.parse import urlencode

from chat_link_contract import (
    CHAT_LINK_DEFAULT_LIFETIME_DAYS,
    normalize_chat_link_reference,
)
from functions_appinsights import log_event
from functions_authentication import (
    get_current_user_id,
    get_current_user_info,
    login_required,
    user_required,
)
from functions_chat_links import (
    ChatLinkError,
    ChatLinkServiceError,
    ChatLinkValidationError,
    authorize_chat_link_owner,
    chat_link_builder_options,
    create_chat_link,
    ensure_chat_links_enabled,
    list_chat_links,
    normalize_chat_link_owner_request,
    resolve_chat_link,
    revoke_chat_link,
)
from functions_settings import get_settings
from functions_ui_pages import is_modern_ui_available
from swagger_wrapper import get_auth_security, swagger_route


MAX_CREATE_REQUEST_BYTES = 512 * 1024


def _chat_link_response(response):
    result = make_response(response)
    result.headers["Cache-Control"] = "no-store"
    result.headers["Pragma"] = "no-cache"
    result.headers["Referrer-Policy"] = "same-origin"
    return result


def _chat_link_error(error):
    if isinstance(error, ChatLinkError):
        log_event(
            "[CHAT_LINKS] Chat link request was refused or unavailable.",
            extra={"code": error.code, "status": error.status_code},
            level=logging.INFO,
            debug_only=True,
        )
        return _chat_link_response(
            (jsonify({
                "error": error.code,
                "message": error.public_message,
            }), error.status_code)
        )
    log_event(
        "[CHAT_LINKS] Unexpected chat link route failure.",
        extra={"error_type": type(error).__name__},
        level=logging.ERROR,
    )
    failure = ChatLinkServiceError()
    return _chat_link_response(
        (jsonify({
            "error": failure.code,
            "message": failure.public_message,
        }), failure.status_code)
    )


def _owner_from_query():
    """The owner a listing or options request names: the caller's personal links by default."""
    kind = request.args.get("owner_kind") or "personal"
    owner_id = request.args.get("owner_id")
    value = {"kind": kind}
    if owner_id is not None and kind != "personal":
        value["id"] = owner_id
    return normalize_chat_link_owner_request(value, get_current_user_id())


def _creator_display_name():
    user_info = get_current_user_info() or {}
    name = user_info.get("displayName")
    return name if isinstance(name, str) else None


def _parse_create_body():
    if (
        request.content_length is None
        or request.content_length > MAX_CREATE_REQUEST_BYTES
    ):
        raise ChatLinkError(
            "chat_link_invalid",
            "Choose a valid chat-link configuration.",
            400,
        )
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        body = {}
    body.setdefault("lifetime_days", CHAT_LINK_DEFAULT_LIFETIME_DAYS)
    return body


def register_route_chat_links(bp):
    @bp.route("/l/<reference>", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def chat_link_navigation(reference):
        normalized_reference = normalize_chat_link_reference(reference)
        if not normalized_reference:
            failure = ChatLinkError(
                "chat_link_unavailable",
                "This chat link is unavailable.",
                404,
            )
            return _chat_link_error(failure)

        settings = get_settings() or {}
        target = (
            f"/v2/chat?{urlencode({'chat_link': normalized_reference})}"
            if is_modern_ui_available(settings=settings)
            else f"/chats?{urlencode({'chat_link': normalized_reference})}"
        )
        response = redirect(target, code=302)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "same-origin"
        return response

    @bp.route("/api/chat-links", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def chat_link_create():
        try:
            user_id = get_current_user_id()
            body = _parse_create_body()
            owner = normalize_chat_link_owner_request(body.pop("owner", None), user_id)
            if owner["kind"] == "global":
                raise ChatLinkValidationError(
                    "Create global links from Control Center."
                )
            created = create_chat_link(
                user_id,
                body,
                owner=owner,
                creator_display_name=_creator_display_name(),
            )
            return _chat_link_response(
                (jsonify(created["projection"]), 201)
            )
        except ChatLinkError as error:
            return _chat_link_error(error)
        except Exception as error:
            return _chat_link_error(error)

    @bp.route("/api/chat-links", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def chat_links_list_own():
        try:
            page_size_value = request.args.get("page_size", "25")
            try:
                page_size = int(page_size_value)
            except ValueError as error:
                raise ChatLinkError(
                    "chat_link_invalid",
                    "Choose a valid page size.",
                    400,
                ) from error
            settings = get_settings()
            ensure_chat_links_enabled(settings)
            owner = _owner_from_query()
            authorize_chat_link_owner(get_current_user_id(), owner, settings=settings)
            result = list_chat_links(
                owner=owner,
                page_size=page_size,
                continuation_token=request.args.get("continuation_token") or None,
            )
            return _chat_link_response(jsonify(result))
        except ChatLinkError as error:
            return _chat_link_error(error)
        except Exception as error:
            return _chat_link_error(error)

    @bp.route("/api/chat-links/options", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def chat_link_options():
        """The agents, models and workspaces a new link for one owner may use."""
        try:
            options = chat_link_builder_options(
                get_current_user_id(),
                _owner_from_query(),
            )
            return _chat_link_response(jsonify(options))
        except ChatLinkError as error:
            return _chat_link_error(error)
        except Exception as error:
            return _chat_link_error(error)

    @bp.route("/api/chat-links/<reference>", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def chat_link_resolve(reference):
        try:
            resolved = resolve_chat_link(reference, get_current_user_id())
            return _chat_link_response(jsonify(resolved["projection"]))
        except ChatLinkError as error:
            return _chat_link_error(error)
        except Exception as error:
            return _chat_link_error(error)

    @bp.route("/api/chat-links/<reference>", methods=["DELETE"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def chat_link_revoke(reference):
        try:
            settings = get_settings()
            ensure_chat_links_enabled(settings)
            revoke_chat_link(reference, get_current_user_id(), settings=settings)
            return _chat_link_response(("", 204))
        except ChatLinkError as error:
            return _chat_link_error(error)
        except Exception as error:
            return _chat_link_error(error)
