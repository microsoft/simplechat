#!/usr/bin/env python3
# test_workflow_web_access_proposals.py
"""
Functional test for workflow proposals that read the web, and for runs delivered with gaps.
Version: 1.0.307
Implemented in: 1.0.307

This test ensures that (run 26, WF-09):

A. A workflow proposed in chat can say a task reads the public web. The planner lists
   ``web_search`` or ``url_fetch`` in the task's task_actions; the server writes the task's
   ``web_access`` only where the deployment lets this user's workflows use it, and the saved
   task runs through the chat runtime with that capability required. A task that reads linked
   pages names only links the user gave. Accepting such a proposal writes the URL Access grant
   from the accepting user's roles, never from the payload.
B. A run whose answer was delivered with points its check could not confirm keeps its
   ``completed`` status and carries a count of such answers, which its alert, its run list and
   what chat reads of it all show.
C. A web search the provider's content filter ended incomplete is a refused request that is
   not made again, not a failure the provider did not explain.
"""

import importlib
import sys
from copy import deepcopy

import pytest

from test_orchestration_harness_routes import modules  # noqa: F401
from test_orchestration_workflow_planning_context import (  # noqa: F401
    AGENT_SETTINGS,
    NOW,
    OWNER,
    PRIVATE,
    USER_INFO,
    _documents,
    _readers,
    wf,
)
from test_orchestration_workflow_propose_capability import (  # noqa: F401
    ANSWER,
    WEEKLY_TRIGGER,
    _normalize,
    _propose,
    _rejection,
    _step,
    ow,
    schema,
)

FEED = "https://www.example.gov/notices/drone-restrictions"
OTHER = "https://www.example.org/elsewhere"
WEB_SETTINGS = {**AGENT_SETTINGS, "enable_url_access": True, "require_member_of_url_access_user": False}
# The saved WF-09 run's task report, scrubbed: what the answer check found, nothing else.
WF09_TASK_REPORT = {
    "status": "incomplete", "reason_code": "completeness_correction_repeated", "delivered_with_gaps": True,
    "requirements": [{"id": "i1", "status": "missing"}], "claims_hold": "unsupported",
}


def _web_task(instructions="Find this weekday's updates to drone flight restrictions and list what changed."):
    return {"title": "Check drone restriction updates", "instructions": instructions, "runner": {"type": "model"}}


def _web_blueprint(task=None, **changes):
    blueprint = {
        "name": "Drone restriction updates", "trigger": deepcopy(WEEKLY_TRIGGER),
        "tasks": [task or _web_task()], "run_as": "none",
    }
    blueprint.update(deepcopy(changes))
    return blueprint


@pytest.fixture
def web_kinds(monkeypatch, modules):  # noqa: F811
    """The deployment offers both web capabilities to orchestration; each test may narrow it."""
    registry = importlib.import_module("functions_orchestration_registry")
    offered = {"ids": ["web_search", "url_fetch"]}
    monkeypatch.setattr(
        registry, "resolve_available_capability_ids",
        lambda settings, allowed_ids=None, request_context=None, candidate_ids=None, **_kwargs: [
            capability for capability in offered["ids"] if capability in (candidate_ids or ())
        ],
    )
    return offered


def _planning(wf, settings=WEB_SETTINGS, user_urls=None, url_access_allowed=True):  # noqa: F811
    return wf.build_workflow_planning_context(
        deepcopy(settings), user_id=OWNER, user_info=deepcopy(USER_INFO), conversation=deepcopy(PRIVATE),
        time_zone="UTC", now=NOW, documents=_documents(wf), readers=_readers([]), user_urls=user_urls,
        url_access_allowed=url_access_allowed,
    )


# ---------------------------------------------------------------------------
# A. What a proposal says a task needs
# ---------------------------------------------------------------------------

def test_the_kinds_are_one_list_in_the_registry_and_the_draft_service(modules):  # noqa: F811
    registry = importlib.import_module("functions_orchestration_registry")
    drafts = importlib.import_module("functions_workflow_drafts")
    assert tuple(drafts.BLUEPRINT_WEB_ACCESS_KINDS) == tuple(registry.WORKFLOW_WEB_TASK_KINDS)
    assert set(registry.WORKFLOW_WEB_TASK_KINDS) <= set(registry.WORKFLOW_TASK_ACTION_KINDS)


def test_the_planner_is_told_the_default_model_can_search_the_web(wf, web_kinds):  # noqa: F811
    planning = _planning(wf)
    assert planning["model_capabilities"]["action_kinds"] == ["web_search", "url_fetch"]
    assert wf.workflow_planner_projection(planning)["default_model"] == {"action_kinds": ["web_search", "url_fetch"]}


def test_reading_linked_pages_follows_url_access(wf, web_kinds):  # noqa: F811
    denied = _planning(wf, url_access_allowed=False)
    assert denied["model_capabilities"]["action_kinds"] == ["web_search"]
    unstated = wf.build_workflow_planning_context(
        deepcopy(WEB_SETTINGS), user_id=OWNER, user_info=deepcopy(USER_INFO), conversation=deepcopy(PRIVATE),
        time_zone="UTC", now=NOW, documents=_documents(wf), readers=_readers([]),
    )
    assert unstated["model_capabilities"]["action_kinds"] == ["web_search"], "URL Access fails closed."


def test_without_web_search_the_planning_context_is_unchanged(wf, web_kinds):  # noqa: F811
    web_kinds["ids"] = []
    planning = _planning(wf)
    assert "model_capabilities" not in planning
    assert "default_model" not in wf.workflow_planner_projection(planning)


def test_the_links_the_user_gave_stay_on_the_server(wf, web_kinds):  # noqa: F811
    planning = _planning(wf, user_urls=[FEED, "", None, FEED + "/2"])
    assert planning["user_urls"] == [FEED, FEED + "/2"]
    assert "user_urls" not in wf.workflow_planner_projection(planning)


def test_links_in_a_task_are_found_as_a_chat_message_links_are(wf):  # noqa: F811
    context = importlib.import_module("functions_orchestration_context")
    text = f"Read {FEED} and <{OTHER}> then {FEED} again, 'https://quoted.example/a'."
    assert wf.request_urls(text) == list(dict.fromkeys(context._extract_urls(text)))
    assert wf.request_urls(None) == []


def test_a_task_that_searches_the_web_runs_on_the_default_model_with_search_required(
    schema, ow, wf, web_kinds,  # noqa: F811
):
    planning = _planning(wf)
    plan = _normalize(schema, planning, [ANSWER, _propose(_web_blueprint(), [["web_search"]])],
                      settings=WEB_SETTINGS)
    task = _step(plan, "propose")["arguments"]["blueprint"]["tasks"][0]
    assert task["web_access"] == ["web_search"], "The server writes what the task reads."
    reason = ow.workflow_proposal_reason([], blueprint=_web_blueprint(task), task_actions=[["web_search"]],
                                         planning=planning)
    assert reason is None, "Before, WF-09 was saved as a model task with no tools."
    used = {"agents": {}, "documents": {}, "sources": {}}
    summary, _stored, _schedule = ow._proposal_summary(_web_blueprint(task), [["web_search"]], planning, used, "UTC")
    assert summary["tasks"][0]["runner"] == "model" and summary["tasks"][0]["action_kinds"] == ["web_search"]


def test_a_task_with_no_kinds_keeps_the_old_shape(schema, wf, web_kinds):  # noqa: F811
    plan = _normalize(schema, _planning(wf), [ANSWER, _propose(_web_blueprint(), [[]])], settings=WEB_SETTINGS)
    assert "web_access" not in _step(plan, "propose")["arguments"]["blueprint"]["tasks"][0]


def test_without_web_search_the_card_says_so(ow, wf, web_kinds):  # noqa: F811
    web_kinds["ids"] = []
    reason = ow.workflow_proposal_reason([], blueprint=_web_blueprint(), task_actions=[["web_search"]],
                                         planning=_planning(wf))
    assert reason == "web_access_unavailable"
    assert ow.WORKFLOW_PROPOSAL_REASON_TEXT["web_access_unavailable"].startswith("Web search")


def test_a_task_that_reads_linked_pages_names_only_links_the_user_gave(schema, wf, web_kinds):  # noqa: F811
    planning = _planning(wf, user_urls=[FEED])
    reads = _web_task(f"Read {FEED} and list the restrictions that changed.")
    plan = _normalize(schema, planning, [ANSWER, _propose(_web_blueprint(reads), [["url_fetch"]])],
                      settings=WEB_SETTINGS)
    assert _step(plan, "propose")["arguments"]["blueprint"]["tasks"][0]["web_access"] == ["url_fetch"]
    for instructions in ("Read the agency's notices page.", f"Read {OTHER} and list what changed."):
        error = _rejection(schema, planning, [ANSWER, _propose(_web_blueprint(_web_task(instructions)),
                                                                [["url_fetch"]])])
        assert error.rule == "workflow_linked_pages_invalid"


def test_saving_the_task_requires_the_capability_and_an_agent_task_cannot_name_it(modules):  # noqa: F811
    drafts = importlib.import_module("functions_workflow_drafts")
    task = {**_web_task(), "web_access": ["web_search"]}
    blueprint = _web_blueprint(task, trigger={**WEEKLY_TRIGGER, "timezone": "UTC"})
    assert drafts.validate_workflow_blueprint(blueprint) == []
    assert drafts._web_chat_execution(["url_fetch", "web_search"]) == {
        "version": 1, "mode": "selected", "required_capabilities": ["web_search", "url_fetch"],
        "visual_requirements": [],
    }
    agent_task = {**task, "runner": {"type": "agent", "agent_ref": "agent-a"}}
    assert [error["code"] for error in drafts._web_access_errors({"tasks": [agent_task]})] == [
        "web_access_runner_invalid",
    ]


def test_the_url_access_grant_comes_only_from_the_accepting_users_roles(modules):  # noqa: F811
    drafts = importlib.import_module("functions_workflow_drafts")
    reads = {"tasks": [{"web_access": ["url_fetch"]}]}
    settings = {"enable_url_access": True, "require_member_of_url_access_user": True}
    grant, errors = drafts._url_access_grant(
        reads, user_id="owner", settings=settings, user_info={"roles": ["User", "UrlAccessUser"]},
    )
    assert errors == [] and grant["url_access_authorized"] is True and grant["url_access_authorized_by"] == "owner"
    grant, errors = drafts._url_access_grant(reads, user_id="owner", settings=settings, user_info={"roles": ["User"]})
    assert grant == {} and [error["code"] for error in errors] == ["web_access_unavailable"]
    grant, errors = drafts._url_access_grant(
        {"tasks": [{"web_access": ["web_search"]}]}, user_id="owner", settings=settings, user_info={"roles": []},
    )
    assert (grant, errors) == ({}, []), "A task that only searches needs no URL Access."
    payload = {"tasks": [{"chat_execution": {"required_capabilities": ["url_fetch"]}}, {"name": "plain"}]}
    assert drafts._payload_web_access_blueprint(payload) == {"tasks": [{"web_access": ["url_fetch"]},
                                                                       {"web_access": []}]}


# ---------------------------------------------------------------------------
# B. A run delivered with points to confirm
# ---------------------------------------------------------------------------

def test_the_run_counts_answers_delivered_with_points_to_confirm(modules):  # noqa: F811
    check = importlib.import_module("functions_workflow_answer_check")
    steps = importlib.import_module("functions_workflow_run_steps")
    wf09 = {"status": "succeeded", "result": {"workflow_result": {"task_completeness": deepcopy(WF09_TASK_REPORT)}}}
    confirmed = {"status": "succeeded", "result": {"workflow_result": {"task_completeness": {"status": "complete"}}}}
    assert check.run_points_to_confirm([wf09]) == 1, "Before, the WF-09 run read as a plain success."
    assert check.run_points_to_confirm([confirmed, {"workflow_result": deepcopy(wf09["result"]["workflow_result"])}]) == 1
    assert check.run_points_to_confirm([confirmed, None, "x"]) == 0
    undelivered = deepcopy(WF09_TASK_REPORT)
    undelivered["delivered_with_gaps"] = False
    assert check.delivered_with_points_to_confirm({"task_completeness": undelivered}) is False
    assert steps.points_to_confirm(wf09["result"]["workflow_result"]) is True


def test_the_alert_says_the_answer_has_points_to_confirm(modules):  # noqa: F811
    runner = importlib.import_module("functions_workflow_runner")
    assert runner._points_to_confirm_line({"points_to_confirm": 0}) == ""
    assert runner._points_to_confirm_line({"points_to_confirm": "x"}) == ""
    assert "everything in the answer" in runner._points_to_confirm_line({"points_to_confirm": 1})
    assert "everything in 2 answers" in runner._points_to_confirm_line({"points_to_confirm": 2})
    content = runner._build_workflow_alert_content(
        {"name": "Drone restriction updates"},
        {"success": True, "status": "completed", "points_to_confirm": 1, "response_preview": "No new updates found."},
        {}, "low", decision={"category": "alert", "severity": "low"},
    )
    assert content["notification_title"].endswith("(points to confirm)")
    assert content["alert_detail"].startswith("Delivered with points to confirm")
    plain = runner._build_workflow_alert_content(
        {"name": "Drone restriction updates"}, {"success": True, "status": "completed", "response_preview": "Done."},
        {}, "low", decision={"category": "alert", "severity": "low"},
    )
    assert "points to confirm" not in plain["notification_title"] + plain["alert_detail"]


def test_chat_reads_the_output_with_its_note(modules):  # noqa: F811
    followup = importlib.import_module("functions_workflow_result_followup")
    nonce = "a" * 32
    result = {"descriptor": {"workflow_name": "Drone restriction updates"}, "excerpts": [
        {"label": "Check", "kind": "text", "final": True, "text": "No new updates found.", "points_to_confirm": True},
        {"label": "Other", "kind": "text", "final": False, "text": "Done."},
    ]}
    text = followup.fence_workflow_result(result, nonce=nonce)
    assert text.count(followup.POINTS_TO_CONFIRM_NOTE) == 1
    assert text.index(followup.POINTS_TO_CONFIRM_NOTE) < text.index("Output 2")


# ---------------------------------------------------------------------------
# C. A search the provider's content filter stopped
# ---------------------------------------------------------------------------

def test_a_content_filtered_search_is_refused_and_not_made_again(modules):  # noqa: F811
    conditions = importlib.import_module("functions_provider_conditions")
    run = {"status": "failed", "provider_run_status": "incomplete", "provider_incomplete_reason": "content_filter"}
    failure = conditions.provider_condition_of_run(run)
    assert failure["code"] == "provider_request_refused", "Before, provider_failed: made again eight times."
    assert failure.get("repeats_on_retry") is True
    other = conditions.provider_condition_of_run({**run, "provider_incomplete_reason": "max_output_tokens"})
    assert other["code"] == "provider_failed"
    assert conditions.provider_facts(incomplete_reason="Content was filtered.")["incomplete_reason"] is None

    class RunError(Exception):
        provider_run_error = {"status": "incomplete", "incomplete_reason": "content_filter"}
        provider_run_read = "run"

    error = RuntimeError("Agent invocation failed")
    error.__cause__ = RunError()
    # A failed agent invocation carries the run's facts along its cause chain; both readers type them.
    assert conditions.provider_condition_of(error)["code"] == "provider_request_refused"
    assert conditions.provider_run_condition_of(error)["code"] == "provider_request_refused"


def test_the_log_keeps_how_the_providers_run_ended(modules):  # noqa: F811
    insights = importlib.import_module("functions_appinsights")
    extra = insights._build_logger_extra("search", {
        "provider_run_status": "incomplete", "provider_incomplete_reason": "content_filter",
        "provider_run_read": "run",
    })
    assert extra["sc_provider_run_status"] == "incomplete"
    assert extra["sc_provider_incomplete_reason"] == "content_filter"
    assert extra["sc_provider_run_read"] == "run"
    free_text = insights._build_logger_extra("search", {"provider_incomplete_reason": "Some sentence here."})
    assert "sc_provider_incomplete_reason" not in free_text


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
