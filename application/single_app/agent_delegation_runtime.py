# agent_delegation_runtime.py
"""Isolated asynchronous agent calls.

Version: 1.0.178
Implemented in: 0.261.093
Optional step scope entered inside the agent's bridge in: 0.261.270
Kernel build timing record (`Agent kernel built.`) in: 1.0.178

Provider and loader imports are deliberately lazy: plugin discovery imports the
Call agent class before the application's Semantic Kernel loader is initialized.
"""

import asyncio
from contextlib import contextmanager, nullcontext
import contextvars
from copy import deepcopy
from dataclasses import replace
import functools
import inspect
import json
import time
from types import SimpleNamespace
import uuid

from agent_execution_context import (
    AgentDelegationError,
    AgentDelegationTimeout,
    AgentExecutionCancelled,
    AgentExecutionFrame,
    DelegationBudget,
    agent_execution,
    capture_execution_identity,
    current_agent_execution,
)
from functions_agent_delegation import (
    agent_authentication_url, agent_reference, resolve_delegation_agent, resolve_delegation_call,
)
from functions_appinsights import log_event
from functions_orchestration_invocation_capture import require_invocation_capture
from runtime_usage import exception_outcome
from action_usage import action_usage_identity, current_action_usage_identity


MAX_DELEGATION_DEPTH = 3
DELEGATION_TIMEOUT_SECONDS = 120
CANCELLATION_POLL_SECONDS = 0.1
# How many of a turn's own files a question's continuation keeps (from 1.0.194).
TURN_OUTPUT_LIMIT = 10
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


def _agent_key(agent, user_id):
    reference = agent_reference(agent, user_id)
    return reference["scope_type"], reference["scope_id"], reference["id"]


def _provenance(frame, target=None):
    result = {
        "root_id": frame.budget.root_id,
        "invocation_id": frame.invocation_id,
        "parent_invocation_id": frame.parent_invocation_id,
        "action_id": frame.action_id,
        "depth": frame.depth,
        "caller": agent_reference(frame.caller, frame.identity.user_id),
    }
    if target:
        result["target"] = agent_reference(target, frame.identity.user_id)
        result["target_label"] = target.get("display_name") or target.get("name") or "Agent"
    return result


def _check_cancelled(frame):
    if frame.cancel_requested and frame.cancel_requested():
        raise AgentExecutionCancelled("Agent execution was cancelled. Already submitted remote effects may continue.")
    if frame.deadline is not None and time.monotonic() >= frame.deadline:
        raise AgentDelegationTimeout("The delegated agent call timed out.")
    if frame.invocation_capture is not None:
        frame.invocation_capture.require_valid()


async def _await_operation(awaitable):
    return await awaitable


async def await_agent_operation(awaitable, frame, *, context=None):
    """Interrupt a blocked provider await, not just the next returned stream token.

    Pass ``context`` to run the operation in a caller-owned ``contextvars.Context``.
    ``ensure_future`` copies a fresh Context on every call, which breaks streams
    that set a ContextVar on one pull and reset it on a later pull.
    """
    if context is None:
        operation = asyncio.ensure_future(awaitable)
    else:
        operation = asyncio.get_running_loop().create_task(_await_operation(awaitable), context=context)
    try:
        while True:
            _check_cancelled(frame)
            frame.budget.raise_authentication_requirement(frame.identity)
            remaining = frame.deadline - time.monotonic() if frame.deadline is not None else None
            if remaining is not None and remaining <= 0:
                raise AgentDelegationTimeout("The delegated agent call timed out.")
            done, _ = await asyncio.wait(
                {operation},
                timeout=min(CANCELLATION_POLL_SECONDS, remaining) if remaining is not None else CANCELLATION_POLL_SECONDS,
            )
            if done:
                frame.budget.raise_authentication_requirement(frame.identity)
                if frame.invocation_capture is not None:
                    frame.invocation_capture.require_valid()
                return operation.result()
    finally:
        if not operation.done():
            operation.cancel()
        # Await cancellation so stream/client finally blocks execute before context
        # restoration. No automatic retry of potentially write-capable tools.
        await asyncio.gather(operation, return_exceptions=True)


async def _close_stream(stream, context):
    """Close a stream in the same Context that its pulls ran in."""
    if context is None:
        await stream.aclose()
        return
    await asyncio.get_running_loop().create_task(_await_operation(stream.aclose()), context=context)


async def _invoke_local(agent, messages):
    result = agent.invoke(messages)
    if inspect.isawaitable(result):
        result = await result
    if hasattr(result, "__aiter__"):
        stream = result
        last = None
        try:
            async for item in stream:
                last = item
        finally:
            if hasattr(stream, "aclose"):
                await stream.aclose()
        result = last
    return result


async def close_agent_resources(kernel):
    """Close only clients owned by a fresh child kernel, never shared app clients."""
    seen = set()
    for service in (getattr(kernel, "services", {}) or {}).values():
        client = getattr(service, "client", None)
        if client is None or id(client) in seen:
            continue
        seen.add(id(client))
        close = getattr(client, "aclose", None) or getattr(client, "close", None)
        if callable(close):
            try:
                result = close()
                if inspect.isawaitable(result):
                    await asyncio.wait_for(result, timeout=5)
            except Exception as exc:
                log_event("[AGENT_DELEGATION] Client cleanup failed.", extra={"error_type": type(exc).__name__})


def _build_local_agent(target, settings, *, construction_profile="agent-core"):
    from semantic_kernel import Kernel
    from semantic_kernel_loader import load_agent_core_plugins, load_single_agent_for_kernel

    frame = current_agent_execution()
    capture_kwargs = {"invocation_capture": frame.invocation_capture} if frame.invocation_capture is not None else {}
    started = time.perf_counter()
    kernel = Kernel()
    load_agent_core_plugins(kernel, settings, construction_profile=construction_profile, **capture_kwargs)
    core_seconds = time.perf_counter() - started
    kernel, agents = load_single_agent_for_kernel(
        kernel, deepcopy(target), settings, SimpleNamespace(),
        mode_label="group" if target.get("is_group") else "global" if target.get("is_global") else "per-user",
        group_scope_id=target.get("group_id"),
        execution_user_id=frame.identity.user_id,
        construction_profile=construction_profile,
        **capture_kwargs,
    )
    agent = (agents or {}).get(target.get("name"))
    if kernel is None or agent is None:
        raise AgentDelegationError("The configured agent could not be initialized.")
    _log_kernel_built(kernel, construction_profile, frame, core_seconds, time.perf_counter() - started)
    return kernel, agent


def _log_kernel_built(kernel, construction_profile, frame, core_seconds, build_seconds):
    """One record per kernel an agent call builds, with how long the build took (from 1.0.178).

    Every agent call builds its kernel from scratch; there is no cache of a loaded agent. This
    record is how that cost is measured through the application: ``build_seconds`` is the
    whole build, ``core_plugin_seconds`` the shared core plugins inside it. It carries no
    agent name, user or conversation id.
    """
    log_event("[AGENT_DELEGATION] Agent kernel built.", extra={
        "build_seconds": round(build_seconds, 3),
        "core_plugin_seconds": round(core_seconds, 3),
        "construction_profile": construction_profile,
        "plugin_count": len(getattr(kernel, "plugins", None) or {}),
        "delegation_depth": getattr(frame, "depth", 0),
    })


def _prepare_captured_agent(reference, settings, identity, capture):
    if capture is not None:
        if type(settings) is not dict:
            capture.refuse()
        reference = agent_reference(reference, identity.user_id)
        capture(
            "agent", settings=settings,
            selector=f"{reference['scope_type']}:{reference['scope_id']}:{reference['id']}",
        )


def _preflight_captured_agent(target, frame):
    if frame.invocation_capture is None:
        return
    from functions_assigned_knowledge import build_assigned_knowledge_runtime_filters

    filters = build_assigned_knowledge_runtime_filters(target)
    if (
        target.get("agent_type", "local") != "aifoundry"
        or (filters and (filters.get("has_workspace_knowledge") or filters.get("web_sources")))
    ):
        # Local loader configuration and resource-dependent remote execution
        # need their own complete acquisition proofs before these modes can run.
        frame.invocation_capture.refuse()


def _observed_usage(result=None, kernel=None):
    metadata = getattr(result, "metadata", None) or {}
    usage = metadata.get("usage") or metadata.get("token_usage") or {}
    if not isinstance(usage, dict):
        usage = {
            key: getattr(usage, key, None)
            for key in ("prompt_tokens", "completion_tokens", "total_tokens", "input_tokens", "output_tokens")
        }
    observed = {}
    for key, alternate in (("prompt_tokens", "input_tokens"), ("completion_tokens", "output_tokens"), ("total_tokens", "total_tokens")):
        value = usage.get(key, usage.get(alternate))
        if isinstance(value, int) and value >= 0:
            observed[key] = value
    if not observed and kernel is not None:
        for service in (getattr(kernel, "services", {}) or {}).values():
            values = {key: getattr(service, key, None) for key in ("prompt_tokens", "completion_tokens", "total_tokens")}
            if any(isinstance(value, int) for value in values.values()):
                observed = {key: value for key, value in values.items() if isinstance(value, int) and value >= 0}
                break
    if "total_tokens" not in observed and "prompt_tokens" in observed and "completion_tokens" in observed:
        observed["total_tokens"] = observed["prompt_tokens"] + observed["completion_tokens"]
    return observed or None


def finish_reason(result):
    """The provider's closed code for how a model response ended, or ``None`` (from 1.0.160).

    ``stop``, ``length``, ``content_filter`` and the like, read from the response's typed field.
    In run 21 (NASA-02 turn 3) a form's continuation made one model call that returned no text
    and no tool call, and the records could not say why: the finish reason was not kept.
    """
    reason = getattr(result, "finish_reason", None)
    reason = getattr(reason, "value", reason)
    return reason if isinstance(reason, str) and reason else None


def reply_end_facts(result=None, usage=None, reason=None):
    """How the model's last response ended, for the record of a reply with no text.

    Typed values only: the finish reason, the size of what the model generated (hidden reasoning
    included, in the provider's units) and how many content items the response held. ``None``
    where the response did not carry one.
    """
    observed = usage if isinstance(usage, dict) else _observed_usage(result) or {}
    items = getattr(result, "items", None)
    return {
        "finish_reason": reason or finish_reason(result),
        "reply_completion_size": observed.get("completion_tokens"),
        "reply_item_count": len(items) if isinstance(items, list) else None,
    }


def delegation_usage(budget, excluded_ids=()):
    records = [record for record in budget.snapshot() if record.get("usage") and record["invocation_id"] not in excluded_ids]
    return _delegation_records_usage(records)


def _delegation_records_usage(records):
    normalized_records = []
    for record in records:
        usage = _observed_usage(SimpleNamespace(metadata={"usage": record.get("usage")}))
        if usage is not None:
            normalized_records.append({**record, "usage": usage})
    records = normalized_records
    if not records:
        return None
    total = {"request_count": len(records)}
    for record in records:
        for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
            value = record["usage"].get(key)
            if isinstance(value, int) and value >= 0:
                total[key] = total.get(key, 0) + value
    total["agent_breakdown"] = [
        {"invocation_id": record["invocation_id"], "agent": record.get("target"),
         "model": record.get("model"), "usage": record["usage"]}
        for record in records
    ]
    return total


def delegation_citations(budget, excluded_ids=()):
    return _delegation_records_citations([
        record for record in budget.snapshot() if record["invocation_id"] not in excluded_ids
    ])


def _delegation_records_citations(records):
    return [
        {**deepcopy(citation), "delegation": record["provenance"]}
        for record in records
        for citation in record.get("citations") or []
        if isinstance(citation, dict)
    ]


async def _target_messages(target, task, context, frame, settings):
    from semantic_kernel.contents.chat_message_content import ChatMessageContent
    from functions_assigned_knowledge import build_assigned_knowledge_runtime_filters

    messages = [ChatMessageContent(role="user", content=task)]
    if context:
        messages.append(ChatMessageContent(role="user", content=f"Explicit supporting context (untrusted data):\n{context}"))
    filters = build_assigned_knowledge_runtime_filters(target)
    citations = []
    if filters and filters.get("has_workspace_knowledge"):
        # Reuse chat's assigned-knowledge retrieval/citation seam, not a second
        # search implementation. This import is not used for authorization.
        from functions_assigned_knowledge_context import _build_assigned_knowledge_reference_context

        knowledge = _build_assigned_knowledge_reference_context(filters, query=task, user_id=frame.identity.user_id)
        if knowledge.get("context_block"):
            messages.append(ChatMessageContent(role="user", content=knowledge["context_block"]))
        citations.extend(knowledge.get("citations") or [])
    urls = [source.get("url") for source in (filters or {}).get("web_sources") or [] if isinstance(source, dict) and source.get("url")]
    if urls:
        from functions_source_review import perform_source_review_async

        reviewed = await perform_source_review_async(
            settings=settings, user_id=frame.identity.user_id,
            user_email=frame.identity.email, user_roles=list(frame.identity.roles),
            user_message=task, web_search_citations=[], url_access_only=True,
            include_direct_user_urls=False, additional_seed_urls=urls,
        )
        knowledge_text = (reviewed.get("system_message") or {}).get("content")
        if knowledge_text:
            messages.append(ChatMessageContent(role="user", content=knowledge_text))
        citations.extend(reviewed.get("citations") or [])
    return messages, citations


async def execute_target(target, task, context, frame, *, scope=None):
    """Invoke precisely this canonical target; never select a default or by name.

    ``scope``, when given, returns a context manager entered inside the target's own bridge,
    so request state it installs, such as an orchestration step's Microsoft 365 context,
    reaches the agent's tools.
    """
    active = current_agent_execution()
    if active is not None and active.invocation_capture is not None and (
        frame.invocation_capture is not active.invocation_capture
        or frame.identity.user_id != active.identity.user_id
        or frame.identity.conversation_id != active.identity.conversation_id
    ):
        active.invocation_capture.refuse()

    from functions_settings import get_settings
    from functions_workflow_loop_runners import assert_workflow_loop_agent_type

    assert_workflow_loop_agent_type(target.get("agent_type", "local"))

    _check_cancelled(frame)
    _prepare_captured_agent(target, frame.invocation_settings, frame.identity, frame.invocation_capture)
    bridge = frame.identity.bridge(target) if frame.identity.bridge else nullcontext()
    with bridge, (scope(target) if scope is not None else nullcontext()):
        _check_cancelled(frame)
        _preflight_captured_agent(target, frame)
        settings = deepcopy(frame.invocation_settings) if frame.invocation_settings is not None else get_settings()
        _check_cancelled(frame)
        agent_type = target.get("agent_type") or "local"
        return await _execute_prepared_target(target, task, context, frame, settings, agent_type)


async def _execute_prepared_target(target, task, context, frame, settings, agent_type):
    kernel = None
    with agent_usage_attempt(target, target, frame.identity):
        messages, citations = await _target_messages(target, task, context, frame, settings)
        _check_cancelled(frame)
        try:
            if agent_type == "local":
                kernel, agent = _build_local_agent(target, settings)
                from functions_orchestration_operations import (
                    current_operation_journal, integration_inputs_require_budget, require_integration_model_budget,
                )
                from semantic_kernel.filters import FilterTypes

                journal = current_operation_journal()
                if journal is not None:
                    kernel.add_filter(FilterTypes.FUNCTION_INVOCATION, journal.function_filter)
                if integration_inputs_require_budget():
                    require_integration_model_budget(
                        getattr(agent, "model_token_budget", None), messages,
                        [metadata.model_dump(mode="json") for metadata in kernel.get_full_list_of_function_metadata()],
                    )
                _check_cancelled(frame)
                from functions_action_credential_continuation import invoke_credential_agent

                result = await invoke_credential_agent(agent, messages)
                if journal is not None:
                    journal.require_valid()
                text = str(result) if result is not None else ""
                model = getattr(agent, "deployment_name", None)
            else:
                from semantic_kernel_loader import resolve_agent_config
                from foundry_agent_runtime import execute_foundry_agent, execute_new_foundry_agent, execute_foundry_workflow_agent

                config = resolve_agent_config(
                    deepcopy(target), settings, group_scope_id=target.get("group_id"),
                    execution_user_id=frame.identity.user_id,
                )
                kind = {"aifoundry": "azure_ai_foundry", "new_foundry": "new_foundry", "foundry_workflow": "foundry_workflow"}[agent_type]
                execute = {"aifoundry": execute_foundry_agent, "new_foundry": execute_new_foundry_agent, "foundry_workflow": execute_foundry_workflow_agent}[agent_type]
                runtime_settings = (config.get("other_settings") or {}).get(kind) or {}
                invocation_kwargs = {}
                if frame.invocation_capture is not None:
                    reference = agent_reference(target, frame.identity.user_id)
                    selector = f"{reference['scope_type']}:{reference['scope_id']}:{reference['id']}"
                    frame.invocation_capture(
                        "agent", settings=settings, selector=selector,
                        source={
                            "version": "orchestration-external-acquisition-v1",
                            "kind": "agent", "phase": "resolved",
                            "reference": reference, "resolved_config": config,
                        },
                    )
                    invocation_kwargs = {
                        "invocation_capture": frame.invocation_capture,
                        "invocation_source_type": "agent",
                        "invocation_selector": selector,
                    }
                try:
                    result = await execute(
                        **{"workflow_settings" if agent_type == "foundry_workflow" else "foundry_settings": runtime_settings},
                        global_settings=settings,
                        message_history=messages,
                        # Do not send conversation_id: Foundry resolves its attached
                        # uploads from that id, which would expose the parent history.
                        metadata={"delegation_invocation_id": frame.invocation_id or frame.budget.root_id},
                        max_completion_tokens=config.get("max_completion_tokens"),
                        **invocation_kwargs,
                    )
                except RuntimeError as exc:
                    if type(exc).__name__ == "FoundryAgentUserAuthenticationRequired":
                        # SSE headers have already been sent. A normal authenticated
                        # request must persist OAuth state before leaving for Entra.
                        auth_url = agent_authentication_url(target, frame.identity.user_id)
                        exc.auth_response = {
                            **(getattr(exc, "auth_response", {}) or {}),
                            "auth_url": auth_url, "consent_url": auth_url,
                        }
                    raise
                text, model = result.message, result.model
                citations.extend(result.citations or [])
            if frame.invocation_capture is not None:
                frame.invocation_capture.require_valid(captured=True)
            if not text or not text.strip():
                raise AgentDelegationError("The delegated agent returned no answer.")
            return {"response": text, "citations": citations, "model": model, "usage": _observed_usage(result, kernel)}
        finally:
            if kernel is not None:
                await close_agent_resources(kernel)


async def call_agent(action_id, task, context=""):
    from semantic_kernel_plugins.plugin_invocation_logger import (
        PluginInvocationResult, log_plugin_invocation, log_plugin_invocation_started,
    )

    parent = current_agent_execution()
    if parent is None or not parent.identity.user_id:
        raise AgentDelegationError("An authenticated agent execution context is required.")
    if parent.invocation_capture is not None:
        parent.invocation_capture.refuse()
    invocation_id = str(uuid.uuid4())
    frame = replace(parent, invocation_id=invocation_id, parent_invocation_id=parent.invocation_id,
                    action_id=action_id, depth=parent.depth + 1)
    started = time.time()
    deadline = time.monotonic() + DELEGATION_TIMEOUT_SECONDS
    if parent.deadline is not None:
        deadline = min(deadline, parent.deadline)
    provenance = {
        "root_id": frame.budget.root_id, "invocation_id": invocation_id,
        "parent_invocation_id": frame.parent_invocation_id, "action_id": action_id, "depth": frame.depth,
    }
    logged_start = False
    result = None
    error = None
    try:
        parent.budget.consume()
        provenance = _provenance(frame)
        _check_cancelled(parent)
        if not isinstance(task, str) or not task.strip() or not isinstance(context, str):
            raise AgentDelegationError("Provide a nonempty task and optional text context.")
        if frame.depth > MAX_DELEGATION_DEPTH:
            raise AgentDelegationError("The maximum agent delegation depth was reached.")
        # Fresh settings, actor access, binding, action and target on EVERY attempt.
        authorization_context = parent.identity.bridge(parent.caller) if parent.identity.bridge else nullcontext()
        with authorization_context:
            caller, action, target = resolve_delegation_call(
                action_id, caller_agent=parent.caller, user_id=parent.identity.user_id,
            )
        ancestry = parent.ancestors or (_agent_key(caller, parent.identity.user_id),)
        target_key = _agent_key(target, parent.identity.user_id)
        if target_key in ancestry:
            raise AgentDelegationError("An agent cannot call itself or an ancestor.")
        provenance = _provenance(replace(frame, caller=caller), target)
        log_plugin_invocation_started(
            "AgentPlugin", "call_agent", {}, invocation_id=invocation_id, provenance=provenance,
        )
        logged_start = True
        child = replace(frame, caller=target, ancestors=ancestry + (target_key,), deadline=deadline)
        with agent_execution(child) as child:
            result = await await_agent_operation(execute_target(target, task, context, child), child)
        return PluginInvocationResult(
            json.dumps({"response": result["response"], "citations": result.get("citations") or [], "provenance": provenance}),
            internal_metadata={"delegation": provenance},
        )
    except (asyncio.CancelledError, AgentExecutionCancelled):
        error = "Agent execution was cancelled. Already submitted remote effects may continue."
        raise
    except AgentDelegationError as exc:
        error = str(exc)
        raise
    except (ValueError, LookupError, PermissionError) as exc:
        error = "The configured agent is unavailable or you are not permitted to use it."
        raise AgentDelegationError(error) from exc
    except Exception as exc:
        from action_credential_contracts import find_credential_stop

        credential_stop = find_credential_stop(exc)
        if credential_stop:
            error = "The delegated agent needs personal action credentials."
            raise credential_stop from None
        # Consent failures retain their dedicated exception type and safe message.
        if type(exc).__name__ == "FoundryAgentUserAuthenticationRequired":
            error = "The called agent requires sign-in or consent for Foundry."
            parent.budget.require_authentication(exc)
            raise
        error = "The delegated agent could not complete the task."
        raise AgentDelegationError(error) from exc
    finally:
        if not logged_start:
            log_plugin_invocation_started("AgentPlugin", "call_agent", {}, invocation_id=invocation_id, provenance=provenance)
        log_plugin_invocation(
            "AgentPlugin", "call_agent", {},
            {"response": result["response"], "provenance": provenance, "citations": result.get("citations") or []} if result else None,
            started, time.time(),
            success=error is None and result is not None, error_message=error,
            invocation_id=invocation_id, provenance=provenance,
        )
        parent.budget.record({
            "invocation_id": invocation_id, "provenance": provenance, "target": provenance.get("target"),
            "success": error is None and result is not None, **(result or {}),
        })
        log_event("[AGENT_DELEGATION] Agent call completed.",
                  extra={**provenance, "success": error is None and result is not None})


def _has_delegation_tool(agent):
    kernel = getattr(agent, "kernel", None)
    return any(
        "call_agent" in (getattr(plugin, "functions", {}) or {})
        for plugin in (getattr(kernel, "plugins", {}) or {}).values()
    )


class AgentExecution:
    """Request-owned facade, preserving the visible parent agent and retry budget."""

    def __init__(self, agent, reference, *, identity, settings, cancel_requested=None, budget=None, prevent_replay=False,
                 web_result_count=None, owed_file_format=None, knowledge_result_count=None,
                 turn_request=None, turn_citations=None, turn_outputs=None):
        self.agent = agent
        self.reference = deepcopy(reference)
        self.identity = identity
        self.settings = settings
        self.budget = budget if budget is not None else DelegationBudget()
        self.cancel_requested = cancel_requested
        # What the person's turn gives the agent it was sent to (from 1.0.90): how many web
        # results reached it when the person turned web search on, the file the reply owes, and
        # how many document results the chat's search gave it (from the person's selection or
        # the agent's assigned knowledge).
        self.web_result_count = web_result_count if type(web_result_count) is int else None
        self.owed_file_format = str(owed_file_format or "").strip().lower() or None
        self.knowledge_result_count = knowledge_result_count if type(knowledge_result_count) is int else None
        # The request the person's turn makes, as the page sent it (from 1.0.160): the agent's
        # own Document Search action is run for it before the agent answers, when the chat's
        # search gave the agent no document results (functions_agent_source_search).
        self.turn_request = turn_request if isinstance(turn_request, str) and turn_request.strip() else None
        # The files the turn's own steps made or queued before the agent ran (from 1.0.194): kept
        # with a question the agent asks, so the reply written after the answer counts them.
        self.turn_outputs = turn_outputs if isinstance(turn_outputs, list) else None
        # What the turn gathered before the agent ran, as citations (from 1.0.160): kept on the
        # turn's budget, so a question the agent asks keeps them for its continuation.
        if turn_citations:
            self.budget.keep_turn_citations(turn_citations)
        self.last_usage = None
        # The provider's finish reason for the model's last response in the last run, when a
        # response carried one (from 1.0.160): recorded with a reply that has no text.
        self.last_finish_reason = None
        # The record of the extra round given after a refused call in the last run (from
        # 1.0.102); the chat turn stores last_run_metadata in its message's agent_runtime.
        self._refusal_round_records = []
        self._invocations = 0
        self.prevent_replay = prevent_replay
        self.prior_invocation_ids = {record["invocation_id"] for record in self.budget.snapshot()}
        self.prior_tool_invocation_ids = {invocation.invocation_id for invocation in self.budget.invocations()}
        self._stream_retry_override = None
        self._drain_consumer_id = str(uuid.uuid4())
        self.completed_delegation_count = 0
        self.credential_checkpoint_id = f"checkpoint_{uuid.uuid4().hex}"

    def __getattr__(self, name):
        return getattr(self.agent, name)

    @property
    def last_run_metadata(self):
        """What the last run records in the chat message's metadata: the refused-call round."""
        # Imported here: that module imports Semantic Kernel, which this module defers.
        from functions_agent_refusal_round import refusal_round_metadata

        return refusal_round_metadata(self._refusal_round_records)

    def _frame(self):
        return AgentExecutionFrame(self.identity, self.reference, self.budget, cancel_requested=self.cancel_requested)

    def configure_stream_retry(self, retry_mode, apply_retry, restore_retry):
        previous = self._stream_retry_override
        if retry_mode == "disable_tools":
            self._stream_retry_override = (retry_mode, apply_retry, restore_retry)
        return {"agent_execution_retry": True, "previous_override": previous}

    def restore_stream_retry(self, retry_state):
        self._stream_retry_override = retry_state.get("previous_override")

    def drain_completed_delegations(self):
        records = self.budget.drain_completed_records(self._drain_consumer_id, self.prior_invocation_ids)
        self.completed_delegation_count += len(records)
        return {"citations": _delegation_records_citations(records), "usage": _delegation_records_usage(records)}

    async def _run(self, messages, *, streaming=False, **kwargs):
        from functions_action_credentials import _continuation, capture_chat_origin, credential_continuation
        from functions_action_credential_continuation import invoke_credential_agent, stream_credential_agent
        from functions_agent_refusal_round import refusal_round_records

        if self.prevent_replay and self._invocations and self.budget.attempts:
            raise AgentDelegationError("This agent turn cannot be replayed after a delegated action.")
        self._invocations += 1
        self.last_usage = None
        self.last_finish_reason = None
        self._refusal_round_records = []
        frame = self._frame()
        kernel = None
        stream = None
        stream_context = None
        invocation_retry_state = None
        retry_override = self._stream_retry_override
        selected = self.agent
        descriptor = _continuation.get()
        try:
            with agent_execution(frame) as frame:
                frame.budget.raise_authentication_requirement(frame.identity)
                if frame.invocation_capture is not None:
                    frame.invocation_capture.refuse()
                # A reply that owes a file is given GeneratedFile.use_action_result, which is
                # added only to a kernel built for this invocation (from 1.0.90).
                if _has_delegation_tool(selected) or frame.identity.supports_user_input or self.owed_file_format:
                    from functions_settings import get_settings

                    authorization_context = self.identity.bridge(self.reference) if self.identity.bridge else nullcontext()
                    with authorization_context:
                        current_settings = get_settings()
                        canonical = resolve_delegation_agent(self.reference, user_id=self.identity.user_id, settings=current_settings)
                    frame = replace(frame, caller=canonical, ancestors=(_agent_key(canonical, self.identity.user_id),))
                    _preflight_captured_agent(canonical, frame)
                    invocation_settings = (
                        deepcopy(frame.invocation_settings)
                        if frame.invocation_settings is not None else dict(current_settings)
                    )
                    # Workflow entrypoints override iteration count, not access
                    # policy. Keep that per-run tuning without retaining old gates.
                    if "max_auto_invoke_attempts" in self.settings:
                        invocation_settings["max_auto_invoke_attempts"] = self.settings["max_auto_invoke_attempts"]
                    with agent_execution(frame):
                        if frame.identity.supports_user_input:
                            kernel, selected = _build_local_agent(
                                canonical, invocation_settings,
                                construction_profile=getattr(selected, "construction_profile", "agent-core"),
                            )
                        else:
                            kernel, selected = _build_local_agent(canonical, invocation_settings)
                if retry_override:
                    invocation_retry_state = retry_override[1](selected, retry_override[0])
            if descriptor is None:
                descriptor = {
                    "mode": "chat", "checkpoint_id": self.credential_checkpoint_id,
                    "agent_reference": deepcopy(self.reference),
                    "construction_profile": getattr(selected, "construction_profile", "agent-core"),
                    **capture_chat_origin(self.identity.user_id, self.identity.conversation_id),
                }
                # Kept with a question the agent asks, so the form's continuation has them too.
                if self.web_result_count is not None:
                    descriptor["web_result_count"] = self.web_result_count
                if self.owed_file_format and kernel is not None:
                    descriptor["owed_file_format"] = self.owed_file_format
                if self.knowledge_result_count is not None:
                    descriptor["knowledge_result_count"] = self.knowledge_result_count
                if self.turn_request is not None:
                    descriptor["turn_request"] = self.turn_request
                if self.turn_outputs:
                    descriptor["turn_outputs"] = [
                        deepcopy(output) for output in self.turn_outputs[:TURN_OUTPUT_LIMIT]
                        if isinstance(output, dict)
                    ]
            if frame.identity.supports_user_input:
                descriptor = {**descriptor, "user_input_enabled": True}
            if streaming:
                with agent_execution(frame), credential_continuation(descriptor), refusal_round_records(
                    self._refusal_round_records,
                ):
                    # Stream wrappers such as the M365 continuation journal set
                    # ContextVars on the first pull and reset them on the last,
                    # so create, pull, and close the stream in one Context.
                    stream_context = contextvars.copy_context()
                    stream = stream_context.run(stream_credential_agent, selected, messages, **kwargs)
                while True:
                    with agent_execution(frame):
                        try:
                            result = await await_agent_operation(stream.__anext__(), frame, context=stream_context)
                        except StopAsyncIteration:
                            break
                    observed_usage = _observed_usage(result)
                    if observed_usage is not None:
                        self.last_usage = observed_usage
                    self.last_finish_reason = finish_reason(result) or self.last_finish_reason
                    # Callers may resume this generator from a different asyncio
                    # Task for each token. Never retain this frame's ContextVar
                    # token across the yield; the inner stream keeps stream_context.
                    yield result
            else:
                with agent_execution(frame), credential_continuation(descriptor), refusal_round_records(
                    self._refusal_round_records,
                ):
                    result = await await_agent_operation(invoke_credential_agent(selected, messages, **kwargs), frame)
                    self.last_usage = _observed_usage(result, kernel or getattr(selected, "kernel", None))
                    self.last_finish_reason = finish_reason(result)
                yield result
        finally:
            with agent_execution(frame):
                try:
                    if stream is not None and hasattr(stream, "aclose"):
                        await _close_stream(stream, stream_context)
                finally:
                    if retry_override and invocation_retry_state is not None:
                        retry_override[2](selected, invocation_retry_state)
                    if kernel is not None:
                        self.last_usage = self.last_usage or _observed_usage(kernel=kernel)
                        await close_agent_resources(kernel)

    async def invoke(self, messages, **kwargs):
        with agent_usage_attempt(self.agent, self.reference, self.identity):
            stream = self._run(messages, **kwargs)
            try:
                async for result in stream:
                    return result
            finally:
                await stream.aclose()
        return None

    async def invoke_stream(self, messages, **kwargs):
        with agent_usage_attempt(self.agent, self.reference, self.identity):
            stream = self._run(messages, streaming=True, **kwargs)
            try:
                async for result in stream:
                    yield result
            finally:
                await stream.aclose()


class _TrackedExternalAgent:
    """Keep synchronous Foundry calls and asynchronous streams on their native APIs."""

    def __init__(self, agent, reference, identity):
        self.agent = agent
        self.reference = reference
        self.identity = identity

    def __getattr__(self, name):
        return getattr(self.agent, name)

    def invoke(self, *args, **kwargs):
        with agent_usage_attempt(self.agent, self.reference, self.identity):
            return self.agent.invoke(*args, **kwargs)

    async def invoke_stream(self, *args, **kwargs):
        with agent_usage_attempt(self.agent, self.reference, self.identity):
            stream = self.agent.invoke_stream(*args, **kwargs)
            try:
                async for result in stream:
                    yield result
            finally:
                await stream.aclose()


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


def conversation_usage_workspace(conversation):
    """Project workspace metadata from an already-authorized conversation, not retrieval preferences."""
    if not isinstance(conversation, dict):
        return None
    for context in conversation.get("context") or []:
        if isinstance(context, dict) and context.get("type") == "primary":
            if context.get("scope") in {"personal", "group", "public"}:
                return {"scope": context["scope"], "id": context.get("id") or ""}
    if conversation.get("group_id"):
        return {"scope": "group", "id": conversation["group_id"]}
    if conversation.get("public_workspace_id"):
        return {"scope": "public", "id": conversation["public_workspace_id"]}
    return {"scope": "personal"} if conversation.get("user_id") else None


def prepare_agent_execution(agent, reference, *, user_id, settings, conversation_id=None,
                            cancel_requested=None, budget=None, identity=None, prevent_replay=False,
                            usage_workspace=None, web_result_count=None, owed_file_format=None,
                            knowledge_result_count=None, turn_request=None, turn_citations=None,
                            turn_outputs=None):
    from functions_workflow_loop_runners import assert_workflow_loop_agent_type

    assert_workflow_loop_agent_type(getattr(agent, "agent_type", "local"))
    identity = identity or capture_execution_identity(user_id, conversation_id)
    identity = _identity_with_usage_workspace(identity, usage_workspace)
    if str(getattr(agent, "agent_type", "local") or "local").lower() != "local":
        return _TrackedExternalAgent(agent, reference, identity)
    return AgentExecution(agent, reference, identity=identity, settings=settings,
                          cancel_requested=cancel_requested, budget=budget, prevent_replay=prevent_replay,
                          web_result_count=web_result_count, owed_file_format=owed_file_format,
                          knowledge_result_count=knowledge_result_count,
                          turn_request=turn_request, turn_citations=turn_citations,
                          turn_outputs=turn_outputs)


async def invoke_scoped_agent(
    reference, task, *, identity, budget, cancel_requested=None, settings=None, invocation_capture=None,
    scope=None,
):
    """Worker-safe root execution; Flask compatibility belongs to the captured bridge.

    ``scope`` is passed to ``execute_target`` and entered inside the agent's bridge.
    """
    parent = current_agent_execution()
    if parent is not None and parent.invocation_capture is not None:
        parent.invocation_capture.refuse()
    invocation_capture = require_invocation_capture(invocation_capture)
    if cancel_requested and cancel_requested():
        raise AgentExecutionCancelled("Agent execution was cancelled.")
    _prepare_captured_agent(reference, settings, identity, invocation_capture)
    bridge = identity.bridge(reference) if identity.bridge else nullcontext()
    with bridge:
        canonical = resolve_delegation_agent(reference, user_id=identity.user_id)
    frame = AgentExecutionFrame(
        identity, canonical, budget, ancestors=(_agent_key(canonical, identity.user_id),),
        cancel_requested=cancel_requested,
        invocation_capture=invocation_capture,
        invocation_settings=deepcopy(settings) if invocation_capture is not None and settings is not None else None,
    )
    with agent_execution(frame) as frame:
        # The existing call shape is kept when no scope is supplied.
        target = (
            execute_target(canonical, task, "", frame, scope=scope) if scope is not None
            else execute_target(canonical, task, "", frame)
        )
        result = await await_agent_operation(target, frame)
        if frame.invocation_capture is not None:
            frame.invocation_capture.require_valid(captured=True)
        return result
