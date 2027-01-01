#!/usr/bin/env python3
# test_workflow_revise_from_chat.py
"""
Functional test for changing, from chat, a workflow this conversation created.
Version: 1.0.326
Implemented in: 1.0.326

This test ensures that a follow-up turn can change the workflow a proposal of this conversation
created, while nobody has edited it in the workflow editor since (before, chat said
the change "should be edited in the workflow editor"):

- ``conversation_proposal_facts`` marks the accepted entry ``revisable`` and carries its
  blueprint; an editor edit, a newer revision or a deleted workflow makes it not revisable;
- a ``workflow_propose`` step may state ``{"kind":"revises","proposal":<handle>}`` only for a
  revisable entry, and ``replaces`` still names only a pending proposal that is not a revision;
- the revision card marks what changes and offers Apply changes, the saved workflow and Deny;
- Apply changes saves the revised definition to the same workflow, once: tasks the revision
  keeps keep their ids, the enabled state stays, the origin records the revision without marking
  the workflow edited, and the update activity is recorded;
- a workflow that changed, is gone or has an active run is refused and nothing is written;
- a newer revision of the same workflow replaces one still waiting on its card;
- the planner is told the contract instead of "a proposal cannot change an accepted workflow".

The production Flask routes, proposal module and workflow draft service run against in-memory
storage, with the network blocked.
"""

import importlib
from copy import deepcopy
from types import SimpleNamespace

import pytest

from test_orchestration_harness_routes import modules  # noqa: F401
from test_orchestration_workflow_proposal_routes import (  # noqa: F401
    BLUEPRINT, CONVERSATION, EMAIL, OWNER, READY_PLANNING, SECOND, STEP, ZONE, accept, code, decision, deny,
    h, listed, login, seed_run, stored_workflow, writes,
)
from test_orchestration_workflow_propose_capability import (  # noqa: F401
    ANSWER, _normalize, _propose, _step, schema, wf,
)
from test_workflow_web_access_proposals import (  # noqa: F401
    FEED, OTHER, WEB_SETTINGS, _planning as _web_planning, _web_blueprint, _web_task, web_kinds,
)
from test_support.orchestration_revisions import AtomicMemoryContainer
from test_support.versioning import assert_app_version_at_least


TURN_ONE = "turn-1"
TURN_TWO = "turn-2"
TURN_THREE = "turn-3"
THIRD = "run_" + "4" * 32
FIRST_TASK = {"title": "Read the readings", "instructions": "Read the latest sensor readings.", "runner": {"type": "model"}}


def test_version_includes_chat_revisions():
    assert_app_version_at_least("1.0.326")


def _facts(h, turn_id):
    runs = list(h.runs.items.values())
    return h.proposals.conversation_proposal_facts(runs, user_id=OWNER, turn_id=turn_id)


def _planning(facts):
    return {**deepcopy(READY_PLANNING), "conversation_proposals": facts}


def _revised(blueprint=None):
    """The created workflow with a first task added and everything else kept."""
    revised = deepcopy(blueprint or BLUEPRINT)
    revised["tasks"] = [deepcopy(FIRST_TASK), *revised["tasks"]]
    return revised


def _accepted(h):
    seed_run(h, turn_id=TURN_ONE, turn_index=1)
    login(h)
    response = accept(h, mode="enabled")
    assert response.status_code == 201, response.get_data(as_text=True)
    return stored_workflow(h)


def seed_revision(h, facts, handle, *, run_id=SECOND, turn_id=TURN_TWO, blueprint=None, turn_index=2):
    """Store a later turn's revision proposal, its sidecar built by the production step builder."""
    blueprint = deepcopy(blueprint or _revised())
    arguments = {
        "blueprint": blueprint, "task_actions": [[] for _ in blueprint["tasks"]],
        "relation": {"kind": "revises", "proposal": handle},
    }
    planning = _planning(facts)
    h.ow._check_relation(arguments, planning)
    context = SimpleNamespace(
        workflow_planning=planning, time_zone=ZONE, user_email=EMAIL, user_roles=["User"],
        conversation_id=CONVERSATION, run_id=run_id,
    )
    producer = SimpleNamespace(run_id=run_id, step_id=STEP, conversation_id=CONVERSATION)
    sidecar, _card = h.ow.build_workflow_proposal(
        {"step_id": STEP, "arguments": arguments}, context, settings=deepcopy(h.settings), user_id=OWNER,
        producer=producer, created_at=h.clock.now,
    )
    assert sidecar["status"] == "ready", sidecar["reason"]
    replaced = h.ow._replace_earlier_proposal({"step_id": STEP, "arguments": arguments}, context, sidecar, user_id=OWNER)
    h.runs.create_item({
        "id": run_id, "run_id": run_id, "conversation_id": CONVERSATION, "user_id": OWNER,
        "turn_id": turn_id, "turn_index": turn_index, "status": "completed",
        "plan": {
            "planner_contract_version": 2, "turn_id": turn_id,
            "steps": [{
                "step_id": STEP, "capability_id": "workflow_propose", "enabled": True, "arguments": arguments,
                "inputs": {}, "outputs": [{"name": "proposal", "kind": "structured-v1"}],
            }],
        },
        "execution_steps": [{
            "step_id": STEP, "capability_id": "workflow_propose", "status": "completed",
            "workflow_proposal": sidecar,
        }],
    })
    return sidecar, h.ow.workflow_proposal_id(run_id, STEP), replaced


# ---------------------------------------------------------------------------
# The fact the planner gets
# ---------------------------------------------------------------------------

def test_a_created_workflow_nobody_edited_is_revisable(h):
    workflow = _accepted(h)
    facts = _facts(h, TURN_TWO)
    [entry] = facts["entries"]
    assert entry["state"] == "created_enabled" and entry["revisable"] is True
    assert entry["blueprint"]["tasks"] == BLUEPRINT["tasks"]
    record = facts["handles"][entry["handle"]]
    assert record["revisable"] is True
    target = record["revision_target"]
    assert target["workflow_id"] == workflow["id"] and target["root_proposal_id"] == h.proposal_id
    definitions = importlib.import_module("functions_workflow_definitions")
    assert target["definition_revision"] == definitions.workflow_definition_revision(workflow)
    # Server-side only: the planner sees the flag, never the workflow id or revision.
    projection = importlib.import_module("functions_orchestration_workflow_context").workflow_planner_projection(
        _planning(facts),
    )
    assert workflow["id"] not in str(projection) and "revision_target" not in str(projection)


def test_an_editor_edit_makes_it_not_revisable_and_revises_is_refused(h):
    workflow = _accepted(h)
    h.workflows.items[(OWNER, workflow["id"])]["origin"]["edited"] = True
    facts = _facts(h, TURN_TWO)
    [entry] = facts["entries"]
    assert entry["revisable"] is False and "revisable" not in facts["handles"][entry["handle"]]
    schema = importlib.import_module("functions_orchestration_schema")
    with pytest.raises(schema.PlanValidationError) as caught:
        h.ow._check_relation(
            {"blueprint": _revised(), "relation": {"kind": "revises", "proposal": entry["handle"]}}, _planning(facts),
        )
    assert caught.value.rule == "workflow_relation_invalid"
    assert "workflow editor" in str(caught.value)


def test_an_accepted_workflow_still_cannot_be_replaced(h):
    _accepted(h)
    facts = _facts(h, TURN_TWO)
    handle = facts["entries"][0]["handle"]
    schema = importlib.import_module("functions_orchestration_schema")
    with pytest.raises(schema.PlanValidationError) as caught:
        h.ow._check_relation({"relation": {"kind": "replaces", "proposal": handle}}, _planning(facts))
    assert caught.value.rule == "workflow_relation_invalid"
    with pytest.raises(schema.PlanValidationError) as missing:
        h.ow._check_relation({}, _planning(facts))
    assert missing.value.rule == "workflow_relation_required" and "revises" in str(missing.value)


def test_a_saved_workflow_this_conversation_did_not_propose_has_no_entry(h):
    # FAA-10's case: a long-standing saved workflow reached through the catalog. No proposal of this
    # conversation made it, so there is no handle a revision could name.
    facts = _facts(h, TURN_TWO)
    assert facts == {"entries": [], "handles": {}}
    schema = importlib.import_module("functions_orchestration_schema")
    with pytest.raises(schema.PlanValidationError):
        h.ow._check_relation({"relation": {"kind": "revises", "proposal": "proposal-anything"}}, _planning(facts))


# ---------------------------------------------------------------------------
# The revision card and Apply changes
# ---------------------------------------------------------------------------

def test_the_revision_card_marks_what_changes(h):
    _accepted(h)
    facts = _facts(h, TURN_TWO)
    sidecar, revision_id, _replaced = seed_revision(h, facts, facts["entries"][0]["handle"])
    assert sidecar["revises"]["root_proposal_id"] == h.proposal_id
    assert sidecar["similar_workflows"] == []
    [card] = listed(h, SECOND)
    assert card["proposal_id"] == revision_id and card["kind"] == "revision"
    assert card["state"] == "pending"
    assert card["actions"] == {
        "accept": True, "edit": False, "deny": True, "create_again": False, "open_workflow": True,
    }
    # The step after the answer is told of it as a change to a workflow (from 1.0.425).
    assert h.proposals.open_proposal_kinds(
        deepcopy(h.runs.items[(CONVERSATION, SECOND)]),
        deepcopy(h.conversations.items[(CONVERSATION, CONVERSATION)]),
        identity={"user_id": OWNER, "roles": ["User"]}, settings=deepcopy(h.settings),
    ) == {"revision"}
    assert [task["changed"] for task in card["summary"]["tasks"]] == [True, False]
    assert card["summary"]["revision"] == {"trigger_changed": False, "removed_tasks": 0}
    assert card["workflow"]["id"] == stored_workflow(h)["id"]


def test_apply_changes_saves_the_revision_once_and_keeps_task_ids(h, monkeypatch):
    workflow = _accepted(h)
    before = deepcopy(workflow)
    updates = []
    monkeypatch.setattr(h.modules.route, "log_workflow_update", lambda **kwargs: updates.append(kwargs))
    facts = _facts(h, TURN_TWO)
    _sidecar, revision_id, _replaced = seed_revision(h, facts, facts["entries"][0]["handle"])

    assert code(accept(h, revision_id, run_id=SECOND, mode="enabled")) == "invalid_request"
    response = accept(h, revision_id, run_id=SECOND)
    assert response.status_code == 200, response.get_data(as_text=True)
    body = response.get_json()
    assert body["applied"] is True and body["state"] == "applied"
    assert body["workflow"]["id"] == workflow["id"]

    saved = stored_workflow(h)
    assert [task["name"] for task in saved["tasks"]] == ["Read the readings", "Review email"]
    # The kept task keeps its id; the new one gets an id of its own.
    assert saved["tasks"][1]["id"] == before["tasks"][0]["id"]
    assert saved["tasks"][0]["id"] not in {task["id"] for task in before["tasks"]}
    assert saved["is_enabled"] is True and saved["trigger_type"] == before["trigger_type"]
    assert saved["origin"]["edited"] is False and saved["origin"]["proposal_id"] == h.proposal_id
    assert saved["origin"]["revision_proposal_id"] == revision_id
    assert len(h.workflows.items) == 1
    assert decision(h, SECOND, revision_id)["state"] == "applied"
    assert [entry["workflow_id"] for entry in updates] == [workflow["id"]]

    [card] = listed(h, SECOND)
    assert card["state"] == "applied"
    assert card["actions"]["accept"] is False and card["actions"]["open_workflow"] is True

    again = accept(h, revision_id, run_id=SECOND)
    assert again.status_code == 200 and again.get_json()["applied"] is False
    assert len(updates) == 1
    assert code(deny(h, revision_id, run_id=SECOND)) == "proposal_accepted"

    # A later turn starts from the applied revision: it is the revisable entry, the original is not.
    later = _facts(h, TURN_THREE)
    by_state = {entry["state"]: entry for entry in later["entries"]}
    assert by_state["applied"]["revisable"] is True and by_state["applied"]["kind"] == "revision"
    assert by_state["applied"]["blueprint"]["tasks"][0]["title"] == "Read the readings"
    assert by_state["created_enabled"]["revisable"] is False


def test_a_workflow_changed_since_the_proposal_is_refused_and_nothing_is_written(h):
    workflow = _accepted(h)
    facts = _facts(h, TURN_TWO)
    _sidecar, revision_id, _replaced = seed_revision(h, facts, facts["entries"][0]["handle"])
    h.workflows.items[(OWNER, workflow["id"])]["description"] = "Changed in the editor."
    [card] = listed(h, SECOND)
    assert card["state"] == "unavailable" and card["reason"] == "workflow_changed"
    assert card["actions"]["accept"] is False and card["actions"]["deny"] is True
    before = writes(h)
    response = accept(h, revision_id, run_id=SECOND)
    assert response.status_code == 409 and code(response) == "workflow_changed"
    assert writes(h) == before
    assert stored_workflow(h)["description"] == "Changed in the editor."


def test_an_active_run_refuses_the_save_and_releases_the_claim(h):
    workflow = _accepted(h)
    facts = _facts(h, TURN_TWO)
    _sidecar, revision_id, _replaced = seed_revision(h, facts, facts["entries"][0]["handle"])
    h.workflows.items[(OWNER, workflow["id"])]["active_run_id"] = "active-run"
    response = accept(h, revision_id, run_id=SECOND)
    assert response.status_code == 409, response.get_data(as_text=True)
    assert code(response) == "workflow_definition_conflict"
    assert decision(h, SECOND, revision_id) is None
    assert [task["name"] for task in stored_workflow(h)["tasks"]] == ["Review email"]


def test_a_deleted_workflow_cannot_take_the_revision(h):
    workflow = _accepted(h)
    facts = _facts(h, TURN_TWO)
    _sidecar, revision_id, _replaced = seed_revision(h, facts, facts["entries"][0]["handle"])
    del h.workflows.items[(OWNER, workflow["id"])]
    [card] = listed(h, SECOND)
    assert card["state"] == "unavailable" and card["reason"] == "workflow_gone"
    assert code(accept(h, revision_id, run_id=SECOND)) == "workflow_gone"


def test_a_newer_revision_replaces_one_still_waiting(h):
    _accepted(h)
    facts = _facts(h, TURN_TWO)
    _sidecar, first_revision, _replaced = seed_revision(h, facts, facts["entries"][0]["handle"])
    later = _facts(h, TURN_THREE)
    revisable = next(entry for entry in later["entries"] if entry.get("revisable"))
    pending = next(entry for entry in later["entries"] if entry["state"] == "pending")
    assert pending["kind"] == "revision" and "revisable" not in pending
    # A pending revision is never replaced by a new workflow.
    schema = importlib.import_module("functions_orchestration_schema")
    with pytest.raises(schema.PlanValidationError):
        h.ow._check_relation({"relation": {"kind": "replaces", "proposal": pending["handle"]}}, _planning(later))
    newer = _revised()
    newer["tasks"][0]["instructions"] = "Read the latest readings and the battery voltage."
    _sidecar, _second_revision, replaced = seed_revision(
        h, later, revisable["handle"], run_id=THIRD, turn_id=TURN_THREE, blueprint=newer, turn_index=3,
    )
    assert replaced == first_revision
    assert decision(h, SECOND, first_revision)["state"] == "replaced"


# ---------------------------------------------------------------------------
# Task ids and alert scopes
# ---------------------------------------------------------------------------

def test_kept_tasks_keep_their_ids_and_alert_scopes_follow(modules):
    drafts = importlib.import_module("functions_workflow_drafts")
    stored = [
        {"id": "kept-a", "name": "Collect", "instructions": "Collect the data."},
        {"id": "kept-b", "name": "Summarize", "instructions": "Summarize it."},
    ]
    payload = {
        "tasks": [
            {"id": "p0", "name": "Check", "instructions": "Check the feed first."},
            {"id": "p1", "name": "Collect", "instructions": "Collect the data."},
            {"id": "p2", "name": "Summarize", "instructions": "Summarize it in three bullets."},
        ],
        "alert_rules": [{"id": "rule", "scope": {"type": "task", "task_id": "p2"}}],
    }
    drafts.keep_revised_task_ids(payload, stored, workflow_id="00000000-0000-0000-0000-000000000001",
                                 revision_proposal_id="revision")
    ids = [task["id"] for task in payload["tasks"]]
    # Same name and instructions first, then same name; the new task's id is its own.
    assert ids[1:] == ["kept-a", "kept-b"]
    assert ids[0] not in {"kept-a", "kept-b", "p0"}
    assert payload["alert_rules"][0]["scope"]["task_id"] == "kept-b"


# ---------------------------------------------------------------------------
# The planner contract
# ---------------------------------------------------------------------------

def test_the_planner_is_told_the_revise_contract(modules):
    planner = importlib.import_module("functions_orchestration_planner")
    text = planner.WORKFLOW_PROPOSAL_INSTRUCTIONS
    assert '{"kind":"revises","proposal":"<handle>"}' in text
    assert '"revisable" is true' in text and '"revisable" false' in text
    assert "A proposal cannot change an accepted workflow" not in text



def test_the_proposal_workflow_read_accepts_an_sdk_point(modules, monkeypatch):  # noqa: F811
    """Owner-runtime evidence for ``read_proposal_workflow``: a real SDK point read is checked as a Mapping."""
    from azure.cosmos._cosmos_responses import CosmosDict

    decisions = importlib.import_module("functions_orchestration_workflow_proposal_decisions")
    personal = importlib.import_module("functions_personal_workflows")
    container = AtomicMemoryContainer("user_id")
    monkeypatch.setattr(personal, "cosmos_personal_workflows_container", container)
    proposal_id = "proposal-sdk-point"
    workflow_id = decisions.orchestration_workflow_id(OWNER, proposal_id)

    assert decisions.read_proposal_workflow(OWNER, proposal_id) is None
    container.upsert_item({
        "id": workflow_id, "user_id": OWNER, "name": "Orbit review",
        "origin": {"source": "orchestration", "proposal_id": proposal_id, "edited": False},
    })
    assert isinstance(container.read_item(item=workflow_id, partition_key=OWNER), CosmosDict)
    record = decisions.read_proposal_workflow(OWNER, proposal_id)
    assert record["id"] == workflow_id and decisions.workflow_revision_holder(record) == proposal_id
    assert decisions.workflow_revisable_from_chat(record) is True
    assert decisions.read_proposal_workflow(OWNER, "another-proposal") is None
    for change in ({"deleting": True}, {"status": "deleting"}, {"origin": {"proposal_id": proposal_id, "one_time": True}}):
        container.upsert_item({**dict(container.read_item(item=workflow_id, partition_key=OWNER)), **change})
        assert decisions.read_proposal_workflow(OWNER, proposal_id) is None
        container.upsert_item({
            "id": workflow_id, "user_id": OWNER, "name": "Orbit review",
            "origin": {"source": "orchestration", "proposal_id": proposal_id, "edited": False},
        })


# ---------------------------------------------------------------------------
# Tasks that read the web
# ---------------------------------------------------------------------------

def test_the_change_marks_cover_what_a_task_reads(modules):  # noqa: F811
    ow = importlib.import_module("functions_orchestration_workflows")
    task = {"title": "Check notices", "instructions": "List what changed.", "runner": {"type": "model"},
            "inputs": ["doc-a"]}
    handles = {"documents": {"doc-a": {"document_id": "1"}, "doc-b": {"document_id": "2"}}}
    base = ow.revision_task_key(task, handles)
    for change in ({"web_access": ["web_search"]}, {"m365_sources": ["mail"]}, {"inputs": ["doc-b"]}, {"inputs": []}):
        assert ow.revision_task_key({**task, **change}, handles) != base, change
    # The same document under another turn's handle is not a change.
    renamed = {"documents": {"doc-z": {"document_id": "1"}}}
    assert ow.revision_task_key({**task, "inputs": ["doc-z"]}, renamed) == base


def test_a_revision_keeps_the_links_the_workflow_already_reads(wf, web_kinds, schema):  # noqa: F811
    ow = importlib.import_module("functions_orchestration_workflows")
    reads = _web_task(f"Read {FEED} and list what changed.")
    base = _web_blueprint({**reads, "web_access": ["url_fetch"]})
    linked = ow.proposal_linked_urls(base)
    assert linked == [FEED]
    # A link in a task that does not read linked pages was never checked, so it is not kept.
    assert ow.proposal_linked_urls(_web_blueprint(reads)) == []

    handle = "proposal-notices-1a2b3c"
    target = {
        "workflow_id": "workflow-1", "root_proposal_id": "p1", "base_proposal_id": "p1", "definition_revision": "r",
        "task_keys": [], "trigger_key": "",
    }
    record = {"run_id": "run-1", "proposal_id": "p1", "state": "created_enabled", "revisable": True,
              "revision_target": target, "linked_urls": linked}
    # The follow-up turn gave no link of its own.
    planning = {**_web_planning(wf), "conversation_proposals": {"entries": [], "handles": {handle: record}}}

    def step(url, relation):
        blueprint = _web_blueprint(_web_task(f"Read {url} and list what changed."), name="Notices, daily")
        proposed = _propose(blueprint, task_actions=[["url_fetch"]])
        proposed["arguments"]["relation"] = relation
        return proposed

    revises = {"kind": "revises", "proposal": handle}
    plan = _normalize(schema, planning, [ANSWER, step(FEED, revises)], settings=WEB_SETTINGS)
    assert _step(plan, "propose")["arguments"]["blueprint"]["tasks"][0]["web_access"] == ["url_fetch"]
    for refused in (step(OTHER, revises), step(FEED, {"kind": "new"})):
        with pytest.raises(schema.PlanValidationError) as caught:
            _normalize(schema, planning, [ANSWER, refused], settings=WEB_SETTINGS)
        assert "did not give" in str(caught.value)


def _linked_step(url, relation):
    blueprint = _web_blueprint(_web_task(f"Read {url} and list what changed."), name="Notices, on the 15th")
    proposed = _propose(blueprint, task_actions=[["url_fetch"]])
    proposed["arguments"]["relation"] = relation
    return proposed


def _refused_link(schema, planning, step):  # noqa: F811
    with pytest.raises(schema.PlanValidationError) as caught:
        _normalize(schema, planning, [ANSWER, step], settings=WEB_SETTINGS)
    return "did not give" in str(caught.value)


def test_replacing_a_pending_proposal_keeps_the_links_it_reads(h, wf, web_kinds, schema):  # noqa: F811
    blueprint = {
        **deepcopy(BLUEPRINT), "run_as": "none",
        "tasks": [{**_web_task(f"Read {FEED} and list what changed."), "web_access": ["url_fetch"]}],
    }
    h.settings.update(enable_url_access=True, require_member_of_url_access_user=False)
    seed_run(h, turn_id=TURN_ONE, turn_index=1, blueprint=blueprint)
    facts = _facts(h, TURN_TWO)
    [entry] = facts["entries"]
    assert entry["state"] == "pending" and "linked_urls" not in entry, "The record stays on the server."
    assert facts["handles"][entry["handle"]]["linked_urls"] == [FEED]

    # "Make it the 15th" gives no link of its own.
    planning = {**_web_planning(wf), "conversation_proposals": facts}
    replaces = {"kind": "replaces", "proposal": entry["handle"]}
    plan = _normalize(schema, planning, [ANSWER, _linked_step(FEED, replaces)], settings=WEB_SETTINGS)
    assert _step(plan, "propose")["arguments"]["blueprint"]["tasks"][0]["web_access"] == ["url_fetch"]
    assert _refused_link(schema, planning, _linked_step(OTHER, replaces)), "Neither the user nor the proposal gave it."
    assert _refused_link(schema, planning, _linked_step(FEED, {"kind": "new"})), "A separate workflow keeps nothing."


def test_changing_a_waiting_revision_keeps_the_link_it_added(wf, web_kinds, schema):  # noqa: F811
    created, waiting, other = "proposal-created-1a", "proposal-waiting-2b", "proposal-other-3c"
    target = {"workflow_id": "workflow-1", "root_proposal_id": "p1", "base_proposal_id": "p1",
              "definition_revision": "r", "task_keys": [], "trigger_key": ""}
    handles = {
        created: {"state": "created_enabled", "revisable": True, "revision_target": target},
        waiting: {"state": "pending", "revises_workflow_id": "workflow-1", "linked_urls": [FEED]},
        other: {"state": "pending", "revises_workflow_id": "workflow-2", "linked_urls": [OTHER]},
    }
    planning = {**_web_planning(wf), "conversation_proposals": {"entries": [], "handles": handles}}
    revises = {"kind": "revises", "proposal": created}
    plan = _normalize(schema, planning, [ANSWER, _linked_step(FEED, revises)], settings=WEB_SETTINGS)
    assert _step(plan, "propose")["arguments"]["blueprint"]["tasks"][0]["web_access"] == ["url_fetch"]
    assert _refused_link(schema, planning, _linked_step(OTHER, revises)), "Another workflow's link is not kept."


def test_url_access_on_apply_comes_from_the_applying_users_roles(h, monkeypatch):
    workflow = _accepted(h)
    settings = {**h.settings, "enable_url_access": True, "require_member_of_url_access_user": True}
    saved = []

    def save(user_id, payload, **kwargs):
        saved.append(deepcopy(payload))
        return deepcopy(workflow)

    monkeypatch.setattr(h.drafts, "revise_personal_workflow", save)
    definitions = importlib.import_module("functions_workflow_definitions")
    # A stored grant must not outlive the applying user's own roles.
    stored = {**deepcopy(workflow), "url_access_enabled": True, "url_access_authorized": True}
    revision = {"proposal_id": "p2", "revised_at": "2026-12-21T00:00:00+00:00",
                "definition_revision": definitions.workflow_definition_revision(stored)}

    def apply(web_access, roles):
        blueprint = _revised()
        blueprint["tasks"][0]["web_access"] = web_access
        return h.drafts.revise_personal_workflow_from_blueprint(
            OWNER, blueprint, {}, workflow=stored, revision=revision, settings=settings,
            user_info={"userId": OWNER, "roles": roles},
        )

    assert apply(["web_search"], ["User", "UrlAccessUser"])["ok"] is True
    assert saved[-1]["url_access_authorized"] is False, "Searching needs no grant, so none is kept."
    assert apply(["url_fetch"], ["User", "UrlAccessUser"])["ok"] is True
    assert (saved[-1]["url_access_authorized"], saved[-1]["url_access_authorized_by"]) == (True, OWNER)
    refused = apply(["url_fetch"], ["User"])
    assert refused["ok"] is False and [error["code"] for error in refused["errors"]] == ["web_access_unavailable"]
    assert len(saved) == 2


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
