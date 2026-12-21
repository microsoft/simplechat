# test_inbound_mcp_probe_failure_logging.py
#!/usr/bin/env python3
"""
Functional test for the inbound MCP Easy Auth exclusion probe when a request fails.
Version: 1.0.288
Implemented in: 1.0.288

This test ensures that when a probe of an inbound MCP endpoint fails at the network
level (a timeout or a refused connection), the Easy Auth exclusion check records a
failed endpoint for every path and logs one warning per failure through the shared
log_event, instead of raising NameError. A fresh process imports the real
application with external I/O blocked and drives three callers:

- check_inbound_mcp_easy_auth_exclusions itself;
- the admin check route, which must answer 409 with the endpoint results;
- the admin settings save that turns inbound MCP on, which must be refused with
  the existing message and write nothing.
"""

from contextlib import ExitStack
import copy
import inspect
import logging
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock, patch

import pytest


ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = ROOT / "application" / "single_app"
TEST_ROOT = ROOT / "functional_tests"
PROBE_FAILED_MESSAGE = "Endpoint probe failed before reaching SimpleChat."
NOT_ENABLED_MESSAGE = (
    "Inbound MCP was not enabled. App Service Authentication is still intercepting one or more "
    "MCP endpoints. Add the required excluded paths, then try enabling it again."
)


def _require(condition, message):
    if not condition:
        raise AssertionError(message)


def _require_failed_endpoints(result, paths, label):
    _require(isinstance(result, dict), f"{label}: the check did not return a result.")
    _require(result.get("success") is False, f"{label}: a failed probe was reported as successful.")
    _require(result.get("required_excluded_paths") == list(paths), f"{label}: the required paths changed.")
    endpoints = result.get("endpoints")
    _require(isinstance(endpoints, list), f"{label}: no endpoint results.")
    _require([entry.get("path") for entry in endpoints] == list(paths), f"{label}: not one entry per path.")
    for entry in endpoints:
        _require(entry == {
            "path": entry["path"],
            "status_code": None,
            "content_type": "",
            "success": False,
            "message": PROBE_FAILED_MESSAGE,
        }, f"{label}: {entry['path']} was not recorded as a failed probe.")


def _require_one_warning_per_path(log_spy, paths, error_type, label):
    _require(log_spy.call_count == len(paths), f"{label}: expected one warning per failed probe.")
    for call, path in zip(log_spy.call_args_list, paths):
        _require(call.args == ("[INBOUND_MCP] Easy Auth exclusion probe request failed.",), f"{label}: wrong log message.")
        _require(call.kwargs.get("level") == logging.WARNING, f"{label}: the failure was not logged as a warning.")
        _require(call.kwargs.get("extra") == {"path": path, "error_type": error_type}, f"{label}: wrong log details.")


def _run_offline_probe():
    # Real application imports must occur inside the external-I/O bootstrap seam.
    from test_support.offline_bootstrap import offline_app_imports

    with offline_app_imports() as offline:
        import app
        from flask import Blueprint, Flask, session
        import requests
        import functions_appinsights
        import functions_mcp_server_config as mcp_config
        import functions_settings as settings_module
        import route_frontend_admin_settings as admin
        _require(not offline.network_attempts, "Application imports attempted network access.")

        # The check must log through the shared application logger, imported by name.
        _require(
            getattr(mcp_config, "log_event", None) is functions_appinsights.log_event,
            "functions_mcp_server_config does not import log_event from functions_appinsights.",
        )

        paths = tuple(mcp_config.INBOUND_MCP_EASY_AUTH_EXCLUDED_PATHS)
        _require(len(paths) > 1, "The probe has fewer paths than expected.")
        failures = (
            requests.Timeout("probe timed out"),
            requests.ConnectionError("connection refused"),
        )

        web = Flask("inbound-mcp-probe-failure")
        web.secret_key = "offline-route-test"
        web.config["VERSION"] = app.app.config["VERSION"]
        admin_blueprint = Blueprint("frontend_admin_settings", __name__)
        admin.register_route_frontend_admin_settings(admin_blueprint)
        web.register_blueprint(admin_blueprint)
        check_route = inspect.unwrap(web.view_functions["frontend_admin_settings.inbound_mcp_easy_auth_check"])
        save_route = inspect.unwrap(web.view_functions["frontend_admin_settings.admin_settings"])

        defaults = settings_module.get_settings(use_cosmos=True)
        _require(not offline.network_attempts, "Offline settings read attempted network access.")
        defaults.update({
            "_etag": "probe-revision",
            "model_endpoints": [],
            "enable_inbound_mcp_server": False,
        })
        forbidden_write = Mock(side_effect=AssertionError("A refused save reached persistence."))

        for failure in failures:
            label = type(failure).__name__
            error_type = type(failure).__name__

            # 1. The check itself records a failed endpoint per path, without raising.
            probe = Mock(side_effect=failure)
            log_spy = Mock()
            with patch.object(mcp_config.requests, "request", probe), patch.object(mcp_config, "log_event", log_spy):
                result = mcp_config.check_inbound_mcp_easy_auth_exclusions("https://probe.invalid/", timeout_seconds=1)
            _require(probe.call_count == len(paths), f"{label}: not every path was probed.")
            _require_failed_endpoints(result, paths, label)
            _require_one_warning_per_path(log_spy, paths, error_type, label)

            # 2. The admin check route answers 409 with the endpoint results.
            probe = Mock(side_effect=failure)
            log_spy = Mock()
            with (
                patch.dict(os.environ, {"WEBSITE_HOSTNAME": ""}),
                patch.object(mcp_config.requests, "request", probe),
                patch.object(mcp_config, "log_event", log_spy),
                web.test_request_context("/api/admin/settings/inbound-mcp/easy-auth-check", method="POST"),
            ):
                response = web.make_response(check_route())
            _require(response.status_code == 409, f"{label}: the check route did not answer 409.")
            _require_failed_endpoints(response.get_json(), paths, f"{label} route")
            _require_one_warning_per_path(log_spy, paths, error_type, f"{label} route")
            _require(not offline.network_attempts, f"{label}: the check route reached the network.")

            # 3. Saving admin settings while turning inbound MCP on is refused.
            probe = Mock(side_effect=failure)
            log_spy = Mock()
            admin_logs = Mock()
            replacements = (
                patch.dict(os.environ, {"ENABLE_MCP_UI": "true", "WEBSITE_HOSTNAME": ""}),
                patch.object(mcp_config.requests, "request", probe),
                patch.object(mcp_config, "log_event", log_spy),
                patch.object(admin, "get_settings", side_effect=lambda: copy.deepcopy(defaults)),
                patch.object(admin, "get_current_user_id", return_value="probe-admin"),
                # Browser availability probing is external I/O; UI tests run separately.
                patch.object(admin, "get_source_review_runtime_capabilities", return_value={
                    "js_rendering_available": False,
                    "playwright_available": False,
                    "chromium_launch_available": False,
                    "message": "Browser availability is not probed by this test.",
                }),
                patch.object(admin, "update_settings", forbidden_write),
                patch.object(admin, "keyvault_model_endpoint_save_helper", forbidden_write),
                patch.object(admin, "keyvault_model_endpoint_cleanup_helper", forbidden_write),
                patch.object(admin, "keyvault_model_endpoint_delete_helper", forbidden_write),
                patch.object(admin, "log_event", admin_logs),
            )
            with ExitStack() as patch_stack:
                for replacement in replacements:
                    patch_stack.enter_context(replacement)
                with web.test_request_context("/admin/settings", method="POST", data={
                    "admin_settings_etag": "probe-revision",
                    "enable_inbound_mcp_server": "on",
                }):
                    response = web.make_response(save_route())
                    flashes = list(session.get("_flashes", []))
            _require(response.status_code == 302, f"{label}: the refused save did not return to the form.")
            _require(response.location.endswith("/admin/settings"), f"{label}: the refused save redirected elsewhere.")
            _require(("danger", NOT_ENABLED_MESSAGE) in flashes, f"{label}: the save did not show the existing message.")
            _require(probe.call_count == len(paths), f"{label}: the save did not probe every path.")
            _require_one_warning_per_path(log_spy, paths, error_type, f"{label} save")
            prevented = [
                call for call in admin_logs.call_args_list
                if call.args and call.args[0] == "[INBOUND_MCP] Prevented enabling inbound MCP because Easy Auth exclusions failed."
            ]
            _require(len(prevented) == 1, f"{label}: the refused save was not logged once.")
            _require_failed_endpoints(
                {"success": False, "required_excluded_paths": list(paths), "endpoints": prevented[0].kwargs["extra"]["endpoints"]},
                paths,
                f"{label} save log",
            )
            _require(not offline.network_attempts, f"{label}: the save reached the network.")

        _require(not forbidden_write.called, "A refused save wrote settings.")


@pytest.mark.parametrize("optimized", (False, True))
def test_inbound_mcp_probe_failure_is_recorded_not_raised(optimized):
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join((str(ROOT), str(APP_ROOT), str(TEST_ROOT)))
    env["PYTHONIOENCODING"] = "utf-8"
    command = [sys.executable]
    if optimized:
        command.append("-O")
    command.extend((str(Path(__file__).resolve()), "--offline-probe"))
    result = subprocess.run(
        command, cwd=ROOT, env=env, capture_output=True,
        text=True, encoding="utf-8", errors="replace", timeout=300,
    )
    _require(result.returncode == 0, result.stdout + result.stderr)


if __name__ == "__main__":
    if "--offline-probe" in sys.argv:
        _run_offline_probe()
    else:
        raise SystemExit(pytest.main([__file__, "-q"]))
