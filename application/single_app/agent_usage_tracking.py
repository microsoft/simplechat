# agent_usage_tracking.py
"""Usage records of agent runs, below the agent runtime and the agents it builds.

``agent_usage_attempt`` records one attempt of an agent. The legacy group chat's members are
tracked by ``track_legacy_group_chat_agent``, which the logging agent applies to its own methods,
so it cannot live in ``agent_delegation_runtime``: that module loads the logging agent.
"""

from contextlib import contextmanager, nullcontext
import contextvars
from dataclasses import replace
import functools
import inspect
import time
import uuid

from action_usage import action_usage_identity, current_action_usage_identity
from agent_execution_context import capture_execution_identity, current_agent_execution
from runtime_usage import exception_outcome


_legacy_group_chat_identity = contextvars.ContextVar("legacy_group_chat_usage_identity", default=None)


@contextmanager
def legacy_group_chat_usage(user_id, conversation_id, *, usage_workspace=None, agent=None):
    """The Classic global orchestrator runs SDK actors outside AgentExecution."""
    identity = _identity_with_usage_workspace(capture_execution_identity(user_id, conversation_id), usage_workspace)
    token = _legacy_group_chat_identity.set(identity)
    outcome_state = {}
    try:
        with action_usage_identity(
            user_id, conversation_id=conversation_id or "", workspace_type=identity.workspace_type,
            group_id=identity.group_id, public_workspace_id=identity.public_workspace_id,
        ), (
            agent_usage_attempt(agent, {
                "id": agent.id, "name": agent.name, "scope_type": "global", "scope_id": "global",
            }, identity, outcome_state=outcome_state) if agent is not None else nullcontext()
        ):
            yield outcome_state
    finally:
        _legacy_group_chat_identity.reset(token)


def track_legacy_group_chat_agent(method):
    """Track only legacy global SDK members, never duplicate the scoped facade."""
    def attempt(agent):
        identity = _legacy_group_chat_identity.get()
        if identity is None or current_agent_execution() is not None:
            return nullcontext()
        return agent_usage_attempt(agent, {
            "id": agent.id, "name": agent.name, "scope_type": "global", "scope_id": "global",
        }, identity)

    if inspect.isasyncgenfunction(method):
        @functools.wraps(method)
        async def stream(agent, *args, **kwargs):
            with attempt(agent):
                result = method(agent, *args, **kwargs)
                try:
                    async for item in result:
                        yield item
                finally:
                    await result.aclose()
        return stream

    @functools.wraps(method)
    async def invoke(agent, *args, **kwargs):
        with attempt(agent):
            return await method(agent, *args, **kwargs)
    return invoke


def _record_agent_run(agent, reference, identity, *, attempt_id, outcome, started):
    """Write the usage record of one finished attempt, successful or not."""
    # Logging owns initialized storage; importing it at discovery time causes bootstrap cycles.
    from functions_activity_logging import log_agent_run

    metadata = reference if isinstance(reference, dict) else {}
    scope = metadata.get("scope_type") or (
        "global" if metadata.get("is_global") else "group" if metadata.get("is_group") else "personal"
    )
    scope_id = metadata.get("scope_id") or metadata.get("group_id") or (
        "global" if scope == "global" else metadata.get("user_id") or identity.user_id
    )
    get_field = agent.get if isinstance(agent, dict) else lambda key, default=None: getattr(agent, key, default)
    workflow_context = current_action_usage_identity()
    log_agent_run(
        user_id=identity.user_id,
        agent_id=metadata.get("id") or get_field("id"),
        agent_name=get_field("name") or metadata.get("name") or "",
        agent_display_name=get_field("display_name") or metadata.get("display_name"),
        scope=scope, scope_id=scope_id,
        group_id=scope_id if scope == "group" else None,
        conversation_id=identity.conversation_id,
        model=get_field("deployment_name"),
        agent_catalog_key=metadata.get("catalog_key"),
        agent_type=get_field("agent_type") or metadata.get("agent_type") or "local",
        attempt_id=attempt_id, outcome=outcome,
        duration_ms=(time.perf_counter() - started) * 1000,
        workflow_id=workflow_context.get("workflow_id", ""),
        run_id=workflow_context.get("run_id", ""),
        trigger_type=workflow_context.get("trigger_type", ""),
        workspace_type=workflow_context.get("workspace_type") or identity.workspace_type,
        workspace_group_id=workflow_context.get("group_id") or identity.group_id,
        workspace_public_workspace_id=workflow_context.get("public_workspace_id") or identity.public_workspace_id,
    )


@contextmanager
def agent_usage_attempt(agent, reference, identity, *, outcome_state=None):
    """Track execution, not response persistence; each retry receives a fresh ID."""
    started = time.perf_counter()
    attempt_id = str(uuid.uuid4())
    outcome = "succeeded"
    try:
        yield
    except BaseException as error:
        outcome = exception_outcome(error)
        raise
    finally:
        if outcome == "succeeded" and outcome_state:
            outcome = outcome_state.get("outcome", outcome)
        _record_agent_run(agent, reference, identity, attempt_id=attempt_id, outcome=outcome, started=started)


def _identity_with_usage_workspace(identity, workspace):
    if not isinstance(workspace, dict):
        return identity
    scope = workspace.get("scope")
    if scope not in {"personal", "group", "public"}:
        return identity
    return replace(
        identity, workspace_type=scope,
        group_id=(workspace.get("id") or "") if scope == "group" else "",
        public_workspace_id=(workspace.get("id") or "") if scope == "public" else "",
    )
