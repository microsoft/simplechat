# test_workflow_runner_m365_time_zone.py
#!/usr/bin/env python3
"""
Functional test for Microsoft 365 times in a classic workflow run's time zone.
Version: 1.0.7
Implemented in: 1.0.7

This test ensures that the classic workflow runner gives a run's Microsoft 365 steps the run's
time zone: the one the run records, which is the schedule's zone for a calendar schedule and
UTC for any other. Before, a classic run gave the Graph mail and calendar tools no zone. A run
scheduled in America/Los_Angeles that asked for Monday's events read Monday as a UTC day, from
4 PM on Sunday to 4 PM on Monday, so it left out a Monday evening event, and it showed every time
in UTC.

The real ``_run_authorized_workflow_impl`` is compiled from the runner with its storage and
messages doubled, and runs whole. Its step, in place of the agent or model dispatch, does what
those do: ``asyncio.run`` around a Semantic Kernel chat call with automatic function calling. A
scripted model asks for one Graph call, and Semantic Kernel runs the real Graph plugin, with
scripted Graph responses, as one of the turn's gathered function calls. So the zone must cross
``asyncio.run`` and Semantic Kernel's tasks to reach the tool, as it does in a deployed run.

Covered: a weekly schedule west of UTC across a day boundary, for events and for mail, through
both the task sequence and the legacy dispatch; a run in UTC, from an interval schedule, which
has no zone; a resumed run, which keeps the zone its first attempt recorded; a run on a worker
thread, as a durable run is, which does not take its caller's zone; and the zone ending with the
run.
"""

import ast
import asyncio
import copy
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, ClassVar

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

# The shared Microsoft 365 provider fixtures live in the provider core suite, and the scripted
# Graph plugin in the mail and calendar search suite.
from test_m365_provider_core import execution, graph_plugins  # noqa: E402,F401
from test_m365_mail_calendar_search import event, ids, message, scripted_plugin  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402

import functions_m365_citations as citations  # noqa: E402
import functions_workflow_schedules as schedules  # noqa: E402
from functions_workspace_conversation_usage import set_workspace_usage_conversation  # noqa: E402
from semantic_kernel import Kernel  # noqa: E402
from semantic_kernel.connectors.ai.chat_completion_client_base import ChatCompletionClientBase  # noqa: E402
from semantic_kernel.connectors.ai.function_choice_behavior import FunctionChoiceBehavior  # noqa: E402
from semantic_kernel.connectors.ai.prompt_execution_settings import PromptExecutionSettings  # noqa: E402
from semantic_kernel.contents import (  # noqa: E402
    AuthorRole, ChatHistory, ChatMessageContent, FunctionCallContent, FunctionResultContent,
)
from semantic_kernel.functions.kernel_plugin import KernelPlugin  # noqa: E402


RUNNER_FILE = Path(__file__).resolve().parents[1] / "application" / "single_app" / "functions_workflow_runner.py"
RUNNER_FUNCTIONS = {"_run_authorized_workflow_impl", "_apply_workflow_run_time_context"}

LOS_ANGELES = "America/Los_Angeles"
NEW_YORK = "America/New_York"
TOKYO = "Asia/Tokyo"
# The run starts at 7:00 AM on Monday 7 December 2026 in Los Angeles.
RUN_STARTED_AT = "2026-12-07T15:00:00+00:00"
MONDAY = "2026-12-07"
# 7:30 PM on Monday 7 December in Los Angeles, already Tuesday in UTC.
MONDAY_EVENING_EVENT = ("monday-evening", "2026-12-08T03:30:00", "2026-12-08T04:00:00")
MONDAY_EVENING_WHEN = "Mon, Dec 7, 2026, 7:30 PM – 8:00 PM PST"
# 7:00 PM on Friday 4 December in Los Angeles, already Saturday in UTC.
FRIDAY_EVENING_EMAIL = ("friday-evening", "2026-12-05T03:00:00Z")
# 11:30 PM on Sunday 29 November in Los Angeles, already Monday in UTC.
SUNDAY_NIGHT_EMAIL = ("sunday-night", "2026-11-30T07:30:00Z")

WEEKLY_LOS_ANGELES = {
    "kind": "calendar", "frequency": "weekly", "days_of_week": ["monday"], "day_of_month": None,
    "time_of_day": "07:00", "timezone": LOS_ANGELES,
}
INTERVAL_HOURLY = {"unit": "hours", "value": 1}
MONDAY_EVENTS = ("get_my_events", {"start_datetime": MONDAY, "end_datetime": MONDAY})
WEEK_OF_MAIL = ("get_my_messages", {"received_from": "2026-11-30", "received_to": "2026-12-04", "folder": "all"})


def test_version_includes_the_workflow_run_time_zone_for_microsoft_365():
    assert_app_version_at_least("1.0.7")


# ---------------------------------------------------------------------------
# A workflow step: asyncio.run around Semantic Kernel's automatic function calling
# ---------------------------------------------------------------------------

class _ScriptedModel(ChatCompletionClientBase):
    """A model that makes one Graph call, then answers. It records what it saw."""

    SUPPORTS_FUNCTION_CALLING: ClassVar[bool] = True
    function_name: str
    arguments: dict[str, Any]
    seen: dict[str, Any]

    async def _inner_get_chat_message_contents(self, chat_history, settings):
        results = [item for item in chat_history.messages[-1].items if isinstance(item, FunctionResultContent)]
        if not results:
            # The zone in force where the model runs, inside the task asyncio.run made.
            self.seen["model_zone"] = citations.get_m365_display_time_zone()
            return [ChatMessageContent(role=AuthorRole.ASSISTANT, items=[FunctionCallContent(
                id="call-1", plugin_name="msgraph", function_name=self.function_name,
                arguments=json.dumps(self.arguments),
            )])]
        self.seen["result"] = results[0].result
        return [ChatMessageContent(role=AuthorRole.ASSISTANT, content="Here is what I found.")]


def _run_step(plugin, function_name, arguments, prompt):
    """What a workflow model or agent step does with a Graph action: one Semantic Kernel chat call."""
    kernel = Kernel()
    kernel.add_plugin(KernelPlugin.from_object(
        "msgraph", {"get_my_events": plugin.get_my_events, "get_my_messages": plugin.get_my_messages},
    ))
    model = _ScriptedModel(ai_model_id="scripted-model", function_name=function_name, arguments=arguments, seen={})
    history = ChatHistory()
    history.add_user_message(prompt)
    settings = PromptExecutionSettings(function_choice_behavior=FunctionChoiceBehavior.Auto())
    replies = asyncio.run(model.get_chat_message_contents(history, settings, kernel=kernel))
    return model.seen, str(replies[0].content)


# ---------------------------------------------------------------------------
# The real run, compiled from the runner with its storage and messages doubled
# ---------------------------------------------------------------------------

def _load_runner(namespace):
    tree = ast.parse(RUNNER_FILE.read_text(encoding="utf-8"), filename=str(RUNNER_FILE))
    nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in RUNNER_FUNCTIONS]
    assert {node.name for node in nodes} == RUNNER_FUNCTIONS
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(RUNNER_FILE), "exec"), namespace)
    return namespace


class _Stopped(Exception):
    """A test double was reached that a completed run never reaches."""


def _unexpected(name):
    def stop(*args, **kwargs):
        raise _Stopped(name)
    return stop


class RunHarness:
    """Runs the real run function; its step runs the Graph tool the way a deployed step does."""

    def __init__(self, plugin, call, *, prior_run=None):
        self.plugin = plugin
        self.function_name, self.arguments = call
        self.prior_run = prior_run
        self.saved_runs = []
        self.observed = {}
        exception = lambda name: type(name, (Exception,), {})  # noqa: E731
        namespace = {
            "RUN_CLOCK_FIELD": "_run_clock",
            "m365_display_time_zone": citations.m365_display_time_zone,
            "is_monitor_workflow": lambda workflow: False,
            "_forget_tagging_stop": lambda workflow: None,
            "workflow_run_time_context": schedules.workflow_run_time_context,
            "WORKFLOW_SCHEDULED_TRIGGER_TYPES": schedules.WORKFLOW_SCHEDULED_TRIGGER_TYPES,
            "RESULTS_RECEIPT_KEY": "results_receipt",
            "set_workspace_usage_conversation": set_workspace_usage_conversation,
            "AgentExecutionCancelled": exception("AgentExecutionCancelled"),
            "M365ApprovalRequired": exception("M365ApprovalRequired"),
            "M365SignInRequired": exception("M365SignInRequired"),
            "WorkflowRunCancelledError": exception("WorkflowRunCancelledError"),
            "create_workflow_run_id": lambda: "run-1",
            "_utc_now_iso": lambda: RUN_STARTED_AT,
            "get_settings": lambda: {},
            "current_workflow_execution": lambda: None,
            "_get_workflow_group_id": lambda workflow: "",
            "_get_workflow_scope": lambda workflow: "personal",
            "_get_workflow_run_record": lambda workflow, run_id: copy.deepcopy(self.prior_run),
            "_save_workflow_run_record": lambda workflow, run_record: self.saved_runs.append(copy.deepcopy(run_record)),
            "_raise_if_workflow_run_cancelled": lambda workflow, run_id: None,
            "_is_workflow_run_cancellation_requested": lambda workflow, run_id: False,
            "_execute_cancelable_workflow_step": lambda workflow, run_id, operation: operation(),
            "workflow_unit": lambda name, operation, inputs=None, replay_safe=False: operation(),
            "_execute_workflow_file_sync": lambda workflow, run_id, trigger_source: None,
            "_apply_file_sync_context_to_workflow": _unexpected("_apply_file_sync_context_to_workflow"),
            # No task here selects documents; test_workflow_selection_since_last_run.py covers that look.
            "_new_document_selection_empty": lambda workflow, settings, run_id: None,
            "collect_selection_marks": lambda execution_result: {},
            "selection_marks_to_save": lambda run, marks: {},
            "_ensure_workflow_conversation": lambda workflow, run_record=None, run_id=None: {"id": "conversation-1"},
            "cosmos_messages_container": None,
            "_create_user_message": lambda conversation_id, workflow, trigger_source, run_id: {"id": "message-1"},
            "_initialize_workflow_assistant_tracking": lambda *args, **kwargs: ("assistant-1", None),
            "_add_workflow_activity_thought": lambda *args, **kwargs: None,
            "_prepare_workflow_url_access_context": lambda *args, **kwargs: {},
            "_workflow_url_access_enabled": lambda workflow: False,
            "_execute_workflow_task_sequence": self._task_sequence,
            "_execute_workflow_dispatch": self._dispatch,
            "_attach_workflow_url_access_result": lambda result, url_access_context: result,
            "_create_assistant_message": lambda *args, **kwargs: {"id": "assistant-1"},
            "_mirror_workflow_visualizations_to_created_conversations": lambda *args, **kwargs: None,
            "_publish_configured_workflow_results": lambda *args, **kwargs: None,
            "_build_response_preview": lambda reply: str(reply or ""),
            "log_workflow_run": lambda **kwargs: None,
            "_create_workflow_priority_alert": lambda *args, **kwargs: None,
            "_finalize_cancelled_workflow_run": _unexpected("_finalize_cancelled_workflow_run"),
            "workflow_policy_failure": lambda exc: None,
            "workflow_run_error_text": lambda exc, settings, **kwargs: str(exc),
            "exception_outcome": lambda exc: None,
            "log_event": lambda *args, **kwargs: None,
            "logging": None,
        }
        self.helpers = _load_runner(namespace)

    def _step(self, prompt):
        # The zone in force in the runner's own thread when it starts the step.
        self.observed["runner_zone"] = citations.get_m365_display_time_zone()
        seen, reply = _run_step(self.plugin, self.function_name, self.arguments, prompt)
        self.observed.update(seen)
        self.observed["prompt"] = prompt
        return {"reply": reply, "workflow_outcome": {"status": "completed", "success": True}}

    def _task_sequence(self, workflow, settings, conversation_id, **kwargs):
        task = workflow["tasks"][0]
        return self._step(f"{task['instructions']}\n\n[Workflow run time]\n{workflow.get('run_time_prompt_context', '')}")

    def _dispatch(self, workflow, settings, conversation_id, run_id, thought_tracker, url_access_context, **kwargs):
        return self._step(workflow["task_prompt"])

    def run(self, workflow, trigger_source="scheduled"):
        result = self.helpers["_run_authorized_workflow_impl"](copy.deepcopy(workflow), trigger_source=trigger_source)
        assert result["success"] is True, result["run"].get("error")
        assert result["run"]["status"] == "completed"
        return result


def _workflow(schedule, *, tasks=False, prompt="What's on my calendar today?", trigger_type="interval"):
    workflow = {
        "id": "workflow-1",
        "user_id": "user-1",
        "name": "Monday briefing",
        "runner_type": "agent",
        "trigger_type": trigger_type,
        "schedule": copy.deepcopy(schedule),
        "task_prompt": prompt,
        "document_action": {"type": "none"},
        "file_sync": {"enabled": False},
        "definition_version": 2 if tasks else 1,
        "run_count": 0,
    }
    if tasks:
        workflow["tasks"] = [{"id": "task-1", "name": "Brief", "instructions": prompt}]
    return workflow


def _calendar(modules, events):
    return scripted_plugin(modules, "calendar", [{"value": [event(*item) for item in events]}])


def _mail(modules, messages):
    return scripted_plugin(modules, "email", [{"value": [message(*item) for item in messages]}])


# ---------------------------------------------------------------------------
# West of UTC, across a day boundary
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("tasks", [True, False], ids=["task_sequence", "legacy_dispatch"])
def test_a_scheduled_run_west_of_utc_reads_the_users_monday_and_shows_its_evening_local(graph_plugins, tasks):
    modules, _ = graph_plugins
    plugin, calls = _calendar(modules, [MONDAY_EVENING_EVENT])
    harness = RunHarness(plugin, MONDAY_EVENTS)

    result = harness.run(_workflow(WEEKLY_LOS_ANGELES, tasks=tasks))

    # The run records the schedule's zone, and its step works in that same zone.
    assert result["run"]["time_zone"] == LOS_ANGELES
    assert harness.saved_runs[0]["time_zone"] == LOS_ANGELES
    # The model was told the run's local date, the day it asks the tool for.
    assert "Current date and time: Monday, 7 December 2026, 07:00 (America/Los_Angeles)" in harness.observed["prompt"]
    # The zone is in force in the runner's thread and inside the task asyncio.run made.
    assert harness.observed["runner_zone"] == harness.observed["model_zone"] == LOS_ANGELES
    # Graph is asked for the user's Monday, midnight to midnight in Los Angeles, in UTC.
    assert calls[0]["params"]["startDateTime"] == "2026-12-07T08:00:00Z"
    assert calls[0]["params"]["endDateTime"] == "2026-12-08T08:00:00Z"
    # What the tool returned to the model, from inside Semantic Kernel's function call.
    tool_result = harness.observed["result"]
    coverage = tool_result["coverage"]
    assert coverage["start_datetime"] == "2026-12-07T00:00:00-08:00"
    assert coverage["end_datetime"] == "2026-12-08T00:00:00-08:00"
    assert coverage["time_zone"] == LOS_ANGELES
    # The event is on the user's Monday, though it is already Tuesday in UTC, and shows local.
    assert ids(tool_result) == ["monday-evening"]
    assert tool_result["value"][0]["when_display"] == MONDAY_EVENING_WHEN
    assert tool_result["display_time_zone"] == LOS_ANGELES
    # The zone applies only inside the run.
    assert citations.get_m365_display_time_zone() is None


def test_a_scheduled_run_west_of_utc_reads_this_weeks_mail_in_the_users_week(graph_plugins):
    modules, _ = graph_plugins
    plugin, calls = _mail(modules, [FRIDAY_EVENING_EMAIL, SUNDAY_NIGHT_EMAIL])
    harness = RunHarness(plugin, WEEK_OF_MAIL)

    harness.run(_workflow(WEEKLY_LOS_ANGELES, prompt="Summarize this week's mail."))

    # Monday 30 November through Friday 4 December in Los Angeles.
    assert calls[0]["params"]["$filter"] == (
        "receivedDateTime ge 2026-11-30T08:00:00Z and receivedDateTime lt 2026-12-05T08:00:00Z"
    )
    tool_result = harness.observed["result"]
    # Friday evening is in the user's week; Sunday night before it is not, though it is Monday in UTC.
    assert ids(tool_result) == ["friday-evening"]
    assert tool_result["value"][0]["received_display"] == "Dec 4, 2026, 7:00 PM PST"
    assert tool_result["coverage"]["received_from"] == "2026-11-30T00:00:00-08:00"
    assert tool_result["coverage"]["received_to"] == "2026-12-05T00:00:00-08:00"
    assert tool_result["coverage"]["time_zone"] == LOS_ANGELES
    assert citations.get_m365_display_time_zone() is None


# ---------------------------------------------------------------------------
# A run in UTC
# ---------------------------------------------------------------------------

def test_a_run_without_a_schedule_zone_reads_and_shows_utc_and_names_it(graph_plugins):
    modules, _ = graph_plugins
    plugin, calls = _calendar(modules, [("monday-utc", "2026-12-07T17:00:00", "2026-12-07T17:30:00")])
    harness = RunHarness(plugin, MONDAY_EVENTS)

    # An interval schedule has no zone, so the run is in UTC.
    result = harness.run(_workflow(INTERVAL_HOURLY))

    assert result["run"]["time_zone"] == "UTC"
    assert harness.observed["model_zone"] == "UTC"
    assert calls[0]["params"]["startDateTime"] == "2026-12-07T00:00:00Z"
    assert calls[0]["params"]["endDateTime"] == "2026-12-08T00:00:00Z"
    tool_result = harness.observed["result"]
    assert tool_result["coverage"]["start_datetime"] == "2026-12-07T00:00:00Z"
    assert tool_result["coverage"]["end_datetime"] == "2026-12-08T00:00:00Z"
    assert tool_result["coverage"]["time_zone"] == "UTC"
    assert tool_result["value"][0]["when_display"] == "Mon, Dec 7, 2026, 5:00 PM – 5:30 PM UTC"
    assert tool_result["display_time_zone"] == "UTC"
    assert citations.get_m365_display_time_zone() is None


# ---------------------------------------------------------------------------
# The run's own zone: a resumed run, and a run on a worker thread
# ---------------------------------------------------------------------------

def test_a_resumed_run_keeps_the_zone_its_first_attempt_recorded(graph_plugins):
    modules, _ = graph_plugins
    plugin, calls = _calendar(modules, [MONDAY_EVENING_EVENT])
    # The run first started in Los Angeles, then waited, say for a Microsoft 365 approval; the
    # schedule has since moved to New York.
    prior_run = {"id": "run-1", "time_zone": LOS_ANGELES, "started_at": RUN_STARTED_AT}
    harness = RunHarness(plugin, MONDAY_EVENTS, prior_run=prior_run)

    result = harness.run(_workflow({**WEEKLY_LOS_ANGELES, "timezone": NEW_YORK}))

    # The tools read in the zone the run records, so its results agree with what it already read.
    assert result["run"]["time_zone"] == LOS_ANGELES
    assert harness.observed["model_zone"] == LOS_ANGELES
    assert calls[0]["params"]["startDateTime"] == "2026-12-07T08:00:00Z"
    assert harness.observed["result"]["coverage"]["time_zone"] == LOS_ANGELES


def test_a_run_on_a_worker_thread_sets_its_own_zone_and_leaves_the_callers(graph_plugins):
    modules, _ = graph_plugins
    plugin, calls = _calendar(modules, [MONDAY_EVENING_EVENT])
    harness = RunHarness(plugin, MONDAY_EVENTS)

    # A durable run runs on a worker thread, which starts with none of its caller's context.
    with citations.m365_display_time_zone(TOKYO), ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(harness.run, _workflow(WEEKLY_LOS_ANGELES)).result()
        assert citations.get_m365_display_time_zone() == TOKYO

    assert result["run"]["time_zone"] == LOS_ANGELES
    assert harness.observed["runner_zone"] == harness.observed["model_zone"] == LOS_ANGELES
    assert calls[0]["params"]["startDateTime"] == "2026-12-07T08:00:00Z"
    assert harness.observed["result"]["coverage"]["time_zone"] == LOS_ANGELES
    assert citations.get_m365_display_time_zone() is None


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
