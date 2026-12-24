#!/usr/bin/env python3
# test_action_published_files_action_loop.py
"""
Functional test for a file a plugin saves while the real action loop runs.
Version: 1.0.478
Implemented in: 1.0.478

This test ensures that a function called through the real plugin, action loop, adapter, capture and executor
may save its declared file and no other, and that the step's stored result keeps the file for the answer. It
is apart from test_action_published_files.py because this loop opens sockets that file's guard refuses.
"""

import importlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "application" / "single_app"), str(ROOT / "functional_tests")]

from test_action_published_files import PLUGIN, action_files, published, save, store  # noqa: E402,F401 (fixture)
from test_orchestration_action_not_found_result import Reply, modules, turn  # noqa: E402,F401 (fixtures)


def test_a_file_saved_inside_the_real_action_loop_is_kept_with_the_steps_result(turn, store, monkeypatch):  # noqa: F811
    openapi = importlib.import_module("semantic_kernel_plugins.openapi_plugin")
    send, refused = openapi.guarded_request, []

    def request(method, url, **kwargs):
        save()
        try:
            action_files.save_action_file(
                PLUGIN, "upload_markdown_document", file_name="x.md", content=b"x", file_format="md",
                user_id="owner", conversation_id="conversation-1",
            )
        except action_files.ActionFileError as error:
            refused.append(error.public_message)
        return send(method, url, **kwargs)

    monkeypatch.setattr(openapi, "guarded_request", request)
    turn.replies = [Reply(200, "{}")]
    run = turn.run()
    step = run.plan["steps"][0]
    assert run.rows[0]["status"] == "completed", run.rows[0]
    assert refused == ["This step may not save a file."] and len(store) == 1
    read = importlib.import_module("functions_orchestration_result_runtime").read_complete_input
    kept = published.published_by_step(
        run.plan, run.context.task_results,
        lambda reference: read(run.context.result_service.open_result(reference, allow_partial=True)), "conversation-1", pytest.fail,
    )
    assert [item["file_name"] for item in kept[step["step_id"]]] == ["sites.geojson"]
    assert "sites.geojson, a GeoJSON file" in json.dumps(turn.compose_calls[0])


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
