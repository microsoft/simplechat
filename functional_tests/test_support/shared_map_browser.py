# shared_map_browser.py
"""The real shared map routes on a Flask app, answered by the real map modules and the map server in memory."""

import contextlib
import importlib.util
import sys

from flask import Blueprint, Flask

from test_support import map_server_harness as harness
from test_support.shared_map_harness import (
    APP_DIR, GROUP_CONVERSATION, STATE, _stub, connect, reset_state, shared_map_modules,
)

PEOPLE = {"owner-1": "Owner", "admin-1": "Admin", "user-1": "DocumentManager", "user-2": "User"}


def _undecorated(function):
    return function


@contextlib.contextmanager
def browser():
    """The shared map routes on a Flask app, as the person in STATE["signed_in"]."""
    reset_state()
    STATE["signed_in"] = "user-1"
    STATE["roles"] = {("team-1", user_id): role for user_id, role in PEOPLE.items()}
    STATE["conversations"][GROUP_CONVERSATION]["members"] = list(PEOPLE)
    with harness.make_client() as test_client, shared_map_modules() as modules:
        session = connect(modules, test_client)
        extra = {
            "functions_authentication": _stub(
                "functions_authentication", get_current_user_id=lambda: STATE["signed_in"],
                get_current_user_info=lambda: {"displayName": f"Name of {STATE['signed_in']}"},
                login_required=_undecorated, user_required=_undecorated,
            ),
            # The snapshot route gives layers their tile tokens. No test here draws a tile, so no action is read.
            "functions_global_actions": _stub("functions_global_actions", get_global_action=lambda *args, **kwargs: None),
            "functions_group_actions": _stub("functions_group_actions", get_group_action=lambda *args, **kwargs: None),
            "functions_personal_actions": _stub("functions_personal_actions", get_personal_action=lambda *args, **kwargs: None),
            "swagger_wrapper": _stub(
                "swagger_wrapper", get_auth_security=lambda: [], swagger_route=lambda **kwargs: _undecorated,
            ),
        }
        saved = {name: sys.modules.get(name) for name in extra}
        sys.modules.update(extra)
        try:
            spec = importlib.util.spec_from_file_location("route_under_test", APP_DIR / "route_backend_shared_maps.py")
            routes = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(routes)
        finally:
            for name, module in saved.items():
                if module is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = module
        # The client that answers from memory. The real one would sign in to Azure.
        routes.MapServerClient = modules.functions_map_artifacts.MapServerClient
        blueprint = Blueprint("maps", __name__)
        routes.register_route_backend_shared_maps(blueprint)
        app = Flask(__name__)
        app.register_blueprint(blueprint)
        yield modules, session, app.test_client()
