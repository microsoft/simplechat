# route_frontend_shared_maps.py
"""The classic interface's full-page viewer for a shared map, opened from a conversation or from Documents.

The page itself holds no map data. Its script reads the map through the shared-map API routes,
which check that the signed-in person can open the conversation or the document before they reach the map server.
The modern interface shows the same map in the chat's live map panel instead.
"""

import re

from flask import abort, render_template, request

from functions_authentication import login_required, user_required
from functions_settings import get_settings, sanitize_settings_for_user
from functions_shared_maps import get_shared_map_server_config
from swagger_wrapper import get_auth_security, swagger_route


MAP_ID_PATTERN = re.compile(r"^map-[0-9a-f]{20}$")
CONVERSATION_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:@-]{1,128}$")
DOCUMENT_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
WORKSPACE_PATTERN = re.compile(r"^(personal|group:[A-Za-z0-9._-]{1,128})$")


def register_route_frontend_shared_maps(bp):
    @bp.route("/maps/<map_id>", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def shared_map_viewer(map_id):
        """Render the shared map viewer for one map, reached through the conversation or the document named in the query."""
        settings = get_settings()
        if get_shared_map_server_config(settings) is None or not MAP_ID_PATTERN.fullmatch(map_id or ""):
            abort(404)
        conversation_id = str(request.args.get("conversation_id") or "").strip()
        document_id = str(request.args.get("document_id") or "").strip()
        workspace = str(request.args.get("workspace") or "personal").strip()
        if document_id:
            if not DOCUMENT_ID_PATTERN.fullmatch(document_id) or not WORKSPACE_PATTERN.fullmatch(workspace):
                abort(404)
            conversation_id = ""
        elif not CONVERSATION_ID_PATTERN.fullmatch(conversation_id):
            abort(404)
        version = str(request.args.get("version") or "").strip()
        public_settings = sanitize_settings_for_user(settings)
        return render_template(
            "shared_map_viewer.html",
            app_settings=public_settings,
            settings=public_settings,
            map_id=map_id,
            conversation_id=conversation_id,
            document_id=document_id,
            workspace=workspace,
            as_of_version=int(version) if version.isdigit() and 0 < int(version) <= 10_000_000 else "",
        )
