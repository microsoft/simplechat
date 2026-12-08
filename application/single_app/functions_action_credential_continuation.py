# functions_action_credential_continuation.py
"""Durable SK tool-boundary continuation, including nested local agents.

Only paused calls are resumed. Completed tool messages remain in the real SK
history; uncertain calls are never restarted. This is not a chat-message retry.

A chat agent's reply that would end its invocation before it consulted its own
sources is given back to it with the typed finding ``knowledge_not_consulted``, as
its question would be (``knowledge_finding_due``). It continues the same thread;
nothing is run again.

A reply that follows a call its function refused for its arguments is given back to it once
with ``argument_refusal_not_acted_on`` and the correction the function gave
(``functions_agent_refusal_round``, from 1.0.102). Every agent invocation run here has it, with
or without a journal: the chat agent, an orchestration step's agent and a delegated agent.
"""

from contextlib import aclosing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import inspect
from copy import deepcopy
from typing import Callable

from semantic_kernel.agents import ChatHistoryAgentThread
from semantic_kernel.contents import ChatHistory, ChatMessageContent, FunctionCallContent, FunctionResultContent
from semantic_kernel.contents.utils.author_role import AuthorRole
from semantic_kernel.filters import FilterTypes

from action_credential_contracts import ActionCredentialError
from agent_interaction_contracts import find_agent_interaction, agent_tool_call_id, UserInputError
from agent_execution_context import current_agent_execution, current_workflow_identity
from functions_action_manifest import get_action_origin
from functions_agent_refusal_round import ARGUMENT_REFUSAL_NOT_ACTED_ON_CODE, refusal_round
import functions_action_credential_state as state
from functions_action_credentials import _continuation, authorize_conversation


_journal = ContextVar("action_credential_journal", default=None)
_call_id = agent_tool_call_id
WAIT_MARKER = "simplechat_action_credentials_waiting"
# Marks the thread message that gave the agent a finding in place of its reply (from 1.0.90).
FINDING_MARKER = "simplechat_returned_finding"
_services = None


@dataclass(frozen=True)
class CredentialContinuationServices:
    collect_sources: Callable
    authorize_source: Callable
    resolve_agent: Callable
    # Builds the plugin that lets an agent decline a request outside its scope, offered beside
    # the question form (from 1.0.59). Injected: the plugin's invocation logger imports the
    # application, which imports this module.
    create_scope_plugin: Callable
    # Builds the plugin that lets an agent name one of its action results as the rows of the
    # file its reply owes (from 1.0.90). Injected for the same reason.
    create_file_plugin: Callable


def configure_action_credential_continuation_services(services):
    global _services
    _services = services


def continuation_services():
    if _services is None:
        raise ActionCredentialError("credential_runtime_unavailable", 503)
    return _services


def journal_active():
    return _journal.get() is not None


def invocation_calls():
    """``(plugin, function)`` of each call made earlier in the running agent invocation, in order.

    A call is listed once it returns, fails or stops to wait on a person; the call running now
    is not. A form's continuation starts from the calls its restored thread holds, the paused
    one included, so the record covers both sides of the form and a replayed call is never the
    first of its kind (from 1.0.90). The names are the kernel's, as the model calls them.
    ``None`` outside a journaled invocation.
    """
    journal = _journal.get()
    return None if journal is None else tuple(journal.calls)


def _call_name(function):
    return (str(getattr(function, "plugin_name", "") or ""), str(getattr(function, "name", "") or ""))


def _thread_calls(history):
    """The calls a restored thread holds: one per function result, a paused one included."""
    return [
        (str(item.plugin_name or ""), str(item.function_name or ""))
        for message in history.messages for item in message.items
        if isinstance(item, FunctionResultContent)
    ]


def _thread_findings(history):
    """The finding codes a restored thread holds as given to the agent in place of a reply."""
    return [
        str(message.metadata[FINDING_MARKER]) for message in history.messages
        if isinstance(message.metadata, dict) and message.metadata.get(FINDING_MARKER)
    ]


def _knowledge_finding_due(journal):
    if journal is None or journal.read_sources is None:
        return None
    # Both were imported when read_sources was set, in _journal_for.
    from functions_agent_turn_scope import unconsulted_sources
    from semantic_kernel_plugins.user_input_plugin import KNOWLEDGE_NOT_CONSULTED_CODE

    if KNOWLEDGE_NOT_CONSULTED_CODE in journal.findings or any(
        plugin_name in journal.interaction_plugins for plugin_name, _function_name in journal.calls
    ):
        return None
    return unconsulted_sources(
        journal.read_sources, journal.calls,
        knowledge_result_count=(_continuation.get() or {}).get("knowledge_result_count"),
    )


def knowledge_finding_due():
    """The agent's own sources, when ``knowledge_not_consulted`` is due now (from 1.0.90).

    Due at the first end of a chat agent's invocation, by a question or by a reply, while it has
    not consulted its own sources (``unconsulted_sources``), and once. An invocation ends once:
    not after a question or a typed decline in it, nor after the finding was given in place of
    a reply. All three hold across a form, from the restored thread. Only for the agent the chat
    turn was sent to, where the question function is offered; ``None`` elsewhere.
    """
    return _knowledge_finding_due(_journal.get())


def _reply_finding(journal):
    """The finding given in place of the agent's reply, as a thread message, or ``None``.

    The reply stays in the thread, and the agent continues its turn from it and the finding; the
    person is never shown it. Written again, a reply stands.
    """
    if journal.pending is not None or journal.failure is not None:
        return None
    sources = _knowledge_finding_due(journal)
    if sources is None:
        return None
    from semantic_kernel_plugins.user_input_plugin import KNOWLEDGE_NOT_CONSULTED_CODE, return_knowledge_finding

    content = return_knowledge_finding(sources, held="reply")
    journal.findings.append(KNOWLEDGE_NOT_CONSULTED_CODE)
    return ChatMessageContent(
        role=AuthorRole.SYSTEM, content=content, metadata={FINDING_MARKER: KNOWLEDGE_NOT_CONSULTED_CODE},
    )


def _refusal_finding(journal, rounds):
    """The correction given in place of a reply that followed a refused call, or ``None``.

    Given once per agent turn, as a thread message the agent continues from, as
    ``_reply_finding`` gives its finding. Never while the turn waits on a person or has failed.
    """
    if journal is not None and (journal.pending is not None or journal.failure is not None):
        return None
    content = rounds.give()
    if content is None:
        return None
    if journal is not None:
        journal.findings.append(ARGUMENT_REFUSAL_NOT_ACTED_ON_CODE)
    return ChatMessageContent(
        role=AuthorRole.SYSTEM, content=content, metadata={FINDING_MARKER: ARGUMENT_REFUSAL_NOT_ACTED_ON_CODE},
    )


async def _function_boundary(context, next):
    journal = _journal.get()
    if journal is None:
        return await next(context)
    if journal.failure:
        raise journal.failure
    if journal.pending:
        journal.deferred.add(_call_id.get())
        raise journal.pending
    try:
        if (_continuation.get() or {}).get("resume"):
            authorize_conversation(journal.user_id, journal.conversation_id)
        await next(context)
    except Exception as error:
        pending = find_agent_interaction(error)
        input_failure = find_agent_interaction(error, UserInputError)
        if pending:
            journal.pending = pending
            journal.deferred.add(_call_id.get())
        elif isinstance(error, ActionCredentialError) or input_failure is not None:
            journal.failure = input_failure or error
        raise
    finally:
        journal.calls.append(_call_name(context.function))
    return None


async def _auto_boundary(context, next):
    journal = _journal.get()
    token = _call_id.set(context.function_call_content.id)
    try:
        await next(context)
    finally:
        _call_id.reset(token)
    if journal and journal.failure:
        context.terminate = True
    if journal and journal.pending:
        context.terminate = True
        if context.function_call_content.id in journal.deferred:
            context.function_result.metadata = {
                **(context.function_result.metadata or {}), WAIT_MARKER: True,
            }
            context.function_result.value = {WAIT_MARKER: True, "message": "This tool call has not completed."}


def install_credential_filters(kernel):
    for kind, attribute, callback in (
        (FilterTypes.FUNCTION_INVOCATION, "function_invocation_filters", _function_boundary),
        (FilterTypes.AUTO_FUNCTION_INVOCATION, "auto_function_invocation_filters", _auto_boundary),
    ):
        if not any(existing is callback for _identity, existing in getattr(kernel, attribute)):
            kernel.add_filter(kind, callback)


class CredentialJournal:
    def __init__(self, kernel, key, signature, user_id, conversation_id):
        descriptor = _continuation.get()
        if not descriptor or not descriptor.get("checkpoint_id"):
            raise ActionCredentialError("credential_continuation_unavailable")
        self.kernel, self.key, self.signature = kernel, key, signature
        self.user_id, self.conversation_id = user_id, conversation_id
        self.checkpoint_id = descriptor["checkpoint_id"]
        self.pending, self.deferred, self.failure = None, set(), None
        self.history = None
        self.loaded = None
        self.sources = []
        # Calls made in this invocation, in order; see invocation_calls.
        self.calls = []
        # What the agent can read, where knowledge_not_consulted applies; the plugins of the
        # question and the typed decline, either of which ends the invocation; and the findings
        # given in place of its reply in this invocation. See knowledge_finding_due.
        self.read_sources = None
        self.interaction_plugins = frozenset()
        self.findings = []
        install_credential_filters(kernel)

    @contextmanager
    def scope(self):
        parent = _journal.get()
        token = _journal.set(self)
        try:
            yield
        finally:
            _journal.reset(token)
            if parent is not None:
                parent.sources.extend(deepcopy(self.sources))

    def collect_sources(self):
        for source in continuation_services().collect_sources():
            if source not in self.sources:
                self.sources.append(source)

    def load(self):
        # New invocations have no retained work. Shared/unused actions must not
        # acquire a dependency on private storage before a credential stop.
        if not (_continuation.get() or {}).get("resume"):
            return None
        try:
            checkpoint = state.read(self.user_id, self.checkpoint_id, record_type="credential_checkpoint")
        except LookupError:
            return None
        if checkpoint["conversation_id"] != self.conversation_id:
            raise ActionCredentialError("credential_checkpoint_changed")
        entry = checkpoint["value"].get(self.key)
        if not entry:
            return None
        if entry["signature"] != self.signature:
            raise ActionCredentialError("credential_execution_changed")
        for value in checkpoint["value"].values():
            for source in value.get("sources") or []:
                continuation_services().authorize_source(source, user_id=self.user_id, purpose="model")
        self.sources = deepcopy(entry.get("sources") or [])
        self.loaded = entry
        history = ChatHistory.restore_chat_history(entry["history"])
        # Replaced, not extended: a resumed invocation loads its thread more than once.
        self.calls = _thread_calls(history)
        self.findings = _thread_findings(history)
        return history

    def save(self, history, *, completed=False, response=None):
        self.collect_sources()
        for _attempt in range(5):
            try:
                checkpoint = state.read(self.user_id, self.checkpoint_id, record_type="credential_checkpoint")
            except LookupError:
                checkpoint = None
            entries = dict(checkpoint["value"]) if checkpoint else {}
            entries[self.key] = {
                "signature": self.signature, "history": history.serialize(), "completed": completed,
                "response": response, "sources": deepcopy(self.sources),
            }
            try:
                state.checkpoint(
                    self.user_id, self.checkpoint_id, self.conversation_id, entries,
                    expected_etag=checkpoint["_etag"] if checkpoint else None,
                )
                return
            except ActionCredentialError as error:
                if error.code != "credential_request_changed":
                    raise
        raise ActionCredentialError("credential_checkpoint_changed")

    async def resume_calls(self, history, *, arguments=None, function_behavior=None):
        calls = {
            item.id: item for message in history.messages for item in message.items
            if isinstance(item, FunctionCallContent)
        }
        for index, message in enumerate(list(history.messages)):
            paused = [
                item for item in message.items
                if isinstance(item, FunctionResultContent) and item.metadata.get(WAIT_MARKER) is True
            ]
            if not paused:
                continue
            if len(paused) != 1 or paused[0].id not in calls:
                raise ActionCredentialError("credential_checkpoint_changed")
            working = ChatHistory(messages=list(history.messages))
            await self.kernel.invoke_function_call(
                calls[paused[0].id], working, arguments=arguments, function_behavior=function_behavior,
            )
            if self.failure:
                raise self.failure
            history.messages[index] = working.messages[-1]
            self.save(history)
            if self.pending:
                raise self.pending


def _signature(agent):
    frame = current_agent_execution()
    configuration = None
    if frame and frame.caller.get("scope_type") and frame.caller.get("id"):
        # Fresh canonical configuration includes knowledge, model and attached
        # action selections; a slim catalogue reference is not a change guard.
        configuration = continuation_services().resolve_agent(frame.caller, user_id=frame.identity.user_id)
    manifests = []
    for plugin in agent.kernel.plugins.values():
        for function in plugin.functions.values():
            instance = getattr(getattr(function, "method", None), "__self__", None)
            manifest = getattr(instance, "manifest", None)
            if manifest:
                origin = get_action_origin(manifest)
                manifests.append({
                    "manifest": manifest,
                    "origin": (origin.scope_type, origin.scope_id, origin.action_id) if origin else None,
                })
    services = []
    for service_id, service in sorted(getattr(agent.kernel, "services", {}).items()):
        client = getattr(service, "client", None)
        services.append({
            "id": service_id, "model": getattr(service, "ai_model_id", None),
            "endpoint": str(getattr(client, "base_url", "")),
            "api_version": getattr(client, "_api_version", None),
        })
    return state.key_for(
        agent.name, agent.instructions, getattr(agent, "deployment_name", None),
        getattr(agent, "azure_endpoint", None), getattr(agent, "api_version", None),
        configuration, manifests, services,
        sorted(item.fully_qualified_name for item in agent.kernel.get_full_list_of_function_metadata()),
    )


def _journal_for(agent, messages):
    frame = current_agent_execution()
    descriptor = _continuation.get()
    if (
        not frame or not descriptor or not state.is_configured()
        or not all(hasattr(agent, field) for field in ("kernel", "name", "instructions", "arguments", "function_choice_behavior"))
    ):
        return None
    interactive = (
        agent.function_choice_behavior is not None
        and current_workflow_identity(frame.identity.user_id, frame.identity.conversation_id) is None
    )
    if descriptor.get("owed_file_format") and frame.depth == 0 and interactive:
        # The descriptor says a file is owed only when AgentExecution built this kernel for the
        # invocation, or a form's continuation did; a delegated agent's results are not named.
        file_plugin_name, file_plugin = continuation_services().create_file_plugin()
        if file_plugin_name not in agent.kernel.plugins:
            agent.kernel.add_plugin(file_plugin, plugin_name=file_plugin_name)
    read_sources = None
    interaction_plugins = frozenset()
    if descriptor.get("user_input_enabled") and interactive:
        # Only invocation-owned interactive kernels reach this path.
        from functions_agent_turn_scope import describe_read_sources
        from semantic_kernel_plugins.user_input_plugin import (
            UserInputPlugin, INTERACTIVE_INPUT_INSTRUCTIONS, USER_INPUT_PLUGIN_NAME, log_question_function_offered,
        )

        if frame.depth == 0 and descriptor.get("mode") == "chat":
            # What the agent the chat turn was sent to can read: its first question or reply in
            # the invocation is given knowledge_not_consulted while it has not consulted it
            # (from 1.0.90). Orchestration steps and delegated agents are unchanged.
            read_sources = describe_read_sources(agent)
        function_present = USER_INPUT_PLUGIN_NAME in agent.kernel.plugins
        if not function_present:
            agent.kernel.add_plugin(
                UserInputPlugin(sources_finding=knowledge_finding_due), plugin_name=USER_INPUT_PLUGIN_NAME,
            )
        # The agent's other interaction: a typed decline for a request outside its scope.
        scope_plugin_name, scope_plugin = continuation_services().create_scope_plugin()
        if scope_plugin_name not in agent.kernel.plugins:
            agent.kernel.add_plugin(scope_plugin, plugin_name=scope_plugin_name)
        # A call to either ends the invocation the typed way; the decline has its own check.
        interaction_plugins = frozenset({USER_INPUT_PLUGIN_NAME, scope_plugin_name})
        instructions = agent.instructions or ""
        instructions_present = instructions.endswith(INTERACTIVE_INPUT_INSTRUCTIONS)
        if not instructions_present:
            agent.instructions = f"{instructions}\n\n{INTERACTIVE_INPUT_INSTRUCTIONS}"
        log_question_function_offered(
            function_already_present=function_present, instructions_already_present=instructions_present,
        )
    key = "root" if frame.depth == 0 and descriptor.get("mode") == "chat" else state.key_for(
        agent.name, [
            message.to_dict() if hasattr(message, "to_dict") else str(message)
            for message in (messages if isinstance(messages, list) else [messages])
        ],
    )
    journal = CredentialJournal(
        agent.kernel, key, _signature(agent), frame.identity.user_id, frame.identity.conversation_id,
    )
    journal.read_sources = read_sources
    journal.interaction_plugins = interaction_plugins
    return journal


async def _prepare_agent(journal, agent, messages, kwargs):
    history = journal.load()
    if history:
        await journal.resume_calls(
            history, arguments=agent.arguments, function_behavior=agent.function_choice_behavior,
        )
        thread = ChatHistoryAgentThread(history)
        return thread, {"messages": None, "thread": thread, **kwargs}
    thread = kwargs.pop("thread", None) or ChatHistoryAgentThread()
    return thread, {"messages": messages, "thread": thread, **kwargs}


async def invoke_credential_agent(agent, messages, **kwargs):
    journal = _journal_for(agent, messages)
    with refusal_round(agent) as rounds:
        if journal is None:
            result = await _invoke_round(agent, rounds, messages=messages, **kwargs)
            thread = getattr(result, "thread", None)
            finding = _refusal_finding(None, rounds) if thread is not None else None
            if finding is not None:
                # The reply followed a refused call: the agent continues from its reply and the
                # correction, and its next reply is the result.
                result = await _invoke_round(agent, rounds, **{**kwargs, "messages": [finding], "thread": thread})
            return result
        with journal.scope():
            loaded = journal.load()
            if loaded is not None and journal.loaded.get("completed"):
                return ChatMessageContent(role="assistant", content=journal.loaded["response"] or "")
            thread, kwargs = await _prepare_agent(journal, agent, messages, kwargs)
            rounds.restore(journal.findings)
            result = await _invoke_round(agent, rounds, **kwargs)
            finding = _reply_finding(journal)
            if finding is not None:
                # The reply ended the invocation before the agent consulted its sources: it
                # continues from its reply and the finding, and its next reply is the result.
                result = await _invoke_round(agent, rounds, **{**kwargs, "messages": [finding]})
            finding = _refusal_finding(journal, rounds)
            if finding is not None:
                result = await _invoke_round(agent, rounds, **{**kwargs, "messages": [finding]})
            if journal.failure:
                raise journal.failure
            journal.collect_sources()
            history = ChatHistory(messages=[message async for message in thread.get_messages()])
            if journal.pending or journal.loaded:
                journal.save(history, completed=journal.pending is None, response=str(result) if result is not None else "")
            if journal.pending:
                raise journal.pending
            return result


async def _invoke_round(agent, rounds, **kwargs):
    result = await _invoke_agent(agent, **kwargs)
    rounds.note_reply(result)
    return result


async def _invoke_agent(agent, **kwargs):
    result = agent.invoke(**kwargs)
    if inspect.isawaitable(result):
        result = await result
    if hasattr(result, "__aiter__"):
        last = None
        async with aclosing(result) as stream:
            async for item in stream:
                last = item
        result = last
    return result


async def stream_credential_agent(agent, messages, **kwargs):
    journal = _journal_for(agent, messages)
    with refusal_round(agent) as rounds:
        if journal is None:
            round_kwargs = {"messages": messages, **kwargs}
            while round_kwargs is not None:
                held, thread = [], None
                async with aclosing(agent.invoke_stream(**round_kwargs)) as stream:
                    async for result in stream:
                        thread = getattr(result, "thread", None) or thread
                        rounds.note_reply(result)
                        if rounds.due():
                            # Held while the reply follows a refused call: if the reply ends the
                            # stream, it goes back to the agent with the correction (1.0.102).
                            held.append(result)
                            continue
                        while held:
                            yield held.pop(0)
                        yield result
                finding = _refusal_finding(None, rounds) if thread is not None else None
                if finding is None:
                    while held:
                        yield held.pop(0)
                    round_kwargs = None
                else:
                    held.clear()
                    round_kwargs = {**kwargs, "messages": [finding], "thread": thread}
            return
        with journal.scope():
            loaded = journal.load()
            if loaded is not None and journal.loaded.get("completed"):
                yield ChatMessageContent(role="assistant", content=journal.loaded["response"] or "")
                return
            thread, kwargs = await _prepare_agent(journal, agent, messages, kwargs)
            rounds.restore(journal.findings)
            round_kwargs = kwargs
            while round_kwargs is not None:
                held = []
                async with aclosing(agent.invoke_stream(**round_kwargs)) as stream:
                    async for result in stream:
                        if journal.pending is not None or journal.failure is not None:
                            continue
                        rounds.note_reply(result)
                        if _knowledge_finding_due(journal) is not None or rounds.due():
                            # Held while the agent has not consulted its sources (from 1.0.90), or
                            # while the reply follows a refused call (from 1.0.102): if the reply
                            # ends the stream first, it goes back to the agent with the finding.
                            held.append(result)
                            continue
                        while held:
                            yield held.pop(0)
                        yield result
                finding = _reply_finding(journal)
                if finding is None:
                    finding = _refusal_finding(journal, rounds)
                if finding is None:
                    while held:
                        yield held.pop(0)
                    round_kwargs = None
                else:
                    held.clear()
                    round_kwargs = {**kwargs, "messages": [finding]}
            if journal.failure:
                raise journal.failure
            journal.collect_sources()
            history = ChatHistory(messages=[message async for message in thread.get_messages()])
            if journal.pending or journal.loaded:
                journal.save(
                    history, completed=journal.pending is None,
                    response=history.messages[-1].content if journal.pending is None and history.messages else None,
                )
            if journal.pending:
                raise journal.pending
