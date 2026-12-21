#!/usr/bin/env python3
# test_workflow_linked_pages_grant.py
"""
Functional test for the URL Access grant of a workflow whose task reads linked pages.
Version: 1.0.326
Implemented in: 1.0.326

This test ensures that, where reading linked pages requires the UrlAccessUser role:

- a user with the role accepts a chat proposal whose task reads linked pages, the saved workflow
  carries the grant, and a run of it restores the role and passes the page read's gate;
- a user without the role is refused and nothing is saved;
- a grant a client sends is dropped, both to the save route and in an edited proposal;
- an applied revision and a save in the workflow editor give the grant again from the saving
  user's current role: an unrelated edit keeps it, and it does not outlive the role.

The production routes, draft service, save functions and gate run against in-memory storage.
"""

import importlib
from copy import deepcopy

import pytest

from test_orchestration_harness_routes import modules  # noqa: F401
from test_orchestration_workflow_proposal_routes import (  # noqa: F401
    BLUEPRINT, OWNER, SECOND, accept, draft, h, login, seed_run, stored_workflow,
)
from test_workflow_revise_from_chat import TURN_ONE, TURN_TWO, _facts, seed_revision


FEED = "https://www.example.gov/notices/drone-restrictions"
GRANT_FIELDS = ("url_access_authorized", "url_access_authorized_by", "url_access_authorized_at")
FORGED = {
    "url_access_authorized": True, "url_access_authorized_by": OWNER,
    "url_access_authorized_at": "2026-01-01T00:00:00+00:00",
}
WITH_ROLE = ("User", "UrlAccessUser")
WITHOUT_ROLE = ("User",)


def _linked_blueprint():
    blueprint = deepcopy(BLUEPRINT)
    blueprint["run_as"] = "none"
    blueprint["tasks"] = [{
        "title": "Check notices", "instructions": f"Read {FEED} and list what changed.",
        "runner": {"type": "model"}, "web_access": ["url_fetch"],
    }]
    return blueprint


@pytest.fixture
def linked(h, monkeypatch):  # noqa: F811
    """The proposal routes with URL Access on for role holders only, and one linked-page proposal."""
    h.settings.update(
        enable_url_access=True, require_member_of_url_access_user=False, enable_chat_orchestration=True,
        chat_orchestration_enabled_capabilities=None,
    )
    personal = importlib.import_module("functions_personal_workflows")
    save_route = importlib.import_module("route_backend_workflows")
    monkeypatch.setattr(personal, "get_settings", lambda *args, **kwargs: deepcopy(h.settings))
    monkeypatch.setattr(save_route, "get_settings", lambda *args, **kwargs: deepcopy(h.settings))
    h.personal, h.save_route = personal, save_route
    seed_run(h, turn_id=TURN_ONE, turn_index=1, blueprint=_linked_blueprint())
    # The seeding helpers propose as a plain user, so the role is required only from here on.
    h.settings["require_member_of_url_access_user"] = True
    return h


def _create(h, roles=WITH_ROLE):  # noqa: F811
    login(h, roles=roles)
    return accept(h, mode="enabled")


def _editor_save(h, monkeypatch, roles, **changes):  # noqa: F811
    """What POST /api/user/workflows does with an editor payload: the route's grant, then the save."""
    definitions = importlib.import_module("functions_workflow_definitions")
    payload = {**definitions.workflow_definition_for_editor(deepcopy(stored_workflow(h))), **changes}
    monkeypatch.setattr(h.save_route, "session", {"user": {"oid": OWNER, "roles": list(roles)}})
    payload = h.save_route._prepare_workflow_url_access_payload(payload, OWNER)
    return h.personal.save_personal_workflow(OWNER, payload, actor_user_id=OWNER)


def _may_read_the_page(h, workflow):  # noqa: F811
    """The registry's own gate, given the roles a run of this saved workflow executes with."""
    execution = importlib.import_module("functions_workflow_chat_execution")
    context = importlib.import_module("agent_execution_context")
    registry = importlib.import_module("functions_orchestration_registry")
    with execution.workflow_chat_identity(workflow, "conversation"):
        roles = context.capture_execution_identity(workflow["user_id"], "conversation").roles
    return registry._url_access_request_gate(h.settings, {"user_roles": list(roles), "message_urls": [FEED]})


def test_a_role_holders_workflow_may_read_its_pages(linked):
    response = _create(linked)
    assert response.status_code == 201, response.get_data(as_text=True)
    workflow = stored_workflow(linked)
    assert workflow["url_access_enabled"] is False, "The workflow-wide switch stays off."
    assert workflow["url_access_authorized"] is True, "Before, the save cleared the grant."
    assert workflow["url_access_authorized_by"] == OWNER and workflow["url_access_authorized_at"]
    assert _may_read_the_page(linked, workflow) is True
    # The run works on its own snapshot of the workflow, which must carry the grant too.
    runtime = importlib.import_module("functions_workflow_runtime")
    assert _may_read_the_page(linked, runtime._snapshot(workflow)) is True
    assert _may_read_the_page(linked, {**workflow, "url_access_authorized": False}) is False


def test_a_user_without_the_role_is_refused(linked):
    response = _create(linked, WITHOUT_ROLE)
    assert response.status_code >= 400
    assert stored_workflow(linked) is None


def test_a_grant_in_an_edited_proposal_is_dropped(linked):
    linked.settings["require_member_of_url_access_user"] = False
    login(linked, roles=WITHOUT_ROLE)
    payload = draft(linked).get_json()["workflow"]
    assert not set(GRANT_FIELDS) & set(payload)
    response = accept(linked, workflow={**payload, **FORGED})
    assert response.status_code == 201, response.get_data(as_text=True)
    assert [stored_workflow(linked)[field] for field in GRANT_FIELDS] == [False, "", ""]


def test_the_save_route_drops_a_grant_the_client_sent(linked, monkeypatch):
    assert _create(linked).status_code == 201
    monkeypatch.setattr(linked.save_route, "session", {"user": {"oid": OWNER, "roles": list(WITHOUT_ROLE)}})
    prepare = linked.save_route._prepare_workflow_url_access_payload
    plain = {"id": "w", "tasks": [{"name": "Plain"}], "url_access_enabled": False, **FORGED}
    assert [prepare(deepcopy(plain), OWNER)[field] for field in GRANT_FIELDS] == [False, "", ""]
    # A task that reads linked pages, where the role is not required: allowed, but no grant is taken.
    linked.settings["require_member_of_url_access_user"] = False
    saved = _editor_save(linked, monkeypatch, WITHOUT_ROLE, **FORGED)
    assert [saved[field] for field in GRANT_FIELDS] == [False, "", ""]


def test_an_editor_save_follows_the_saving_users_role(linked, monkeypatch):
    assert _create(linked).status_code == 201
    renamed = _editor_save(linked, monkeypatch, WITH_ROLE, name="Notices, renamed")
    assert renamed["name"] == "Notices, renamed"
    assert renamed["url_access_authorized"] is True, "An unrelated edit keeps the grant."
    assert _may_read_the_page(linked, renamed) is True

    before = deepcopy(stored_workflow(linked))
    with pytest.raises(PermissionError):
        _editor_save(linked, monkeypatch, WITHOUT_ROLE, name="Again")
    assert stored_workflow(linked) == before, "A user who lost the role cannot save the page read."

    task = {key: value for key, value in before["tasks"][0].items() if key != "chat_execution"}
    dropped = _editor_save(linked, monkeypatch, WITH_ROLE, tasks=[task])
    assert dropped["url_access_authorized"] is False, "No task reads linked pages, so no grant is kept."


def test_the_save_never_inherits_or_keeps_a_grant_no_task_needs(linked):
    assert _create(linked).status_code == 201
    definitions = importlib.import_module("functions_workflow_definitions")
    payload = definitions.workflow_definition_for_editor(deepcopy(stored_workflow(linked)))
    for field in GRANT_FIELDS:
        payload.pop(field, None)
    built, _existing = linked.personal.build_personal_workflow_document(OWNER, deepcopy(payload), OWNER)
    assert built["url_access_authorized"] is False, "A caller that states no grant gets none."
    built, _existing = linked.personal.build_personal_workflow_document(OWNER, {**deepcopy(payload), **FORGED}, OWNER)
    assert built["url_access_authorized"] is True
    plain = {**payload, **FORGED, "tasks": [
        {key: value for key, value in payload["tasks"][0].items() if key != "chat_execution"},
    ]}
    built, _existing = linked.personal.build_personal_workflow_document(OWNER, plain, OWNER)
    assert built["url_access_authorized"] is False


@pytest.mark.parametrize("roles,authorized", [(WITH_ROLE, True), (WITHOUT_ROLE, False)])
def test_an_applied_revision_follows_the_applying_users_role(linked, roles, authorized):
    assert _create(linked).status_code == 201
    facts = _facts(linked, TURN_TWO)
    revised = _linked_blueprint()
    revised["tasks"].append({"title": "Summarize", "instructions": "Summarize the list.", "runner": {"type": "model"}})
    linked.settings["require_member_of_url_access_user"] = False
    _sidecar, proposal_id, _replaced = seed_revision(
        linked, facts, facts["entries"][0]["handle"], blueprint=revised,
    )
    linked.settings["require_member_of_url_access_user"] = True
    before = deepcopy(stored_workflow(linked))
    login(linked, roles=roles)
    response = accept(linked, proposal_id, run_id=SECOND)
    workflow = stored_workflow(linked)
    if authorized:
        assert response.status_code == 200, response.get_data(as_text=True)
        assert len(workflow["tasks"]) == 2 and workflow["url_access_authorized"] is True
        assert _may_read_the_page(linked, workflow) is True
    else:
        assert response.status_code >= 400
        assert workflow["tasks"] == before["tasks"], "Nothing was saved."


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
