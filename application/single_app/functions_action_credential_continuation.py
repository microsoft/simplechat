# functions_action_credential_continuation.py
"""Durable SK tool-boundary continuation, including nested local agents.

Only paused calls are resumed. Completed tool messages remain in the real SK
history; uncertain calls are never restarted. This is not a chat-message retry.

The agent a chat turn is sent to starts from its own documents: when it has a Document Search
action and the chat's search gave it no document results, that action's search is run for the
turn's request before the agent's first model call, and the call and its result open the
agent's thread (``functions_agent_source_search``, from 1.0.160). This replaces the typed
finding ``knowledge_not_consulted`` (1.0.90), which asked the agent to search and which no
agent acted on in run 21.

A reply that follows a call its function refused for its arguments is given back to it once
with ``argument_refusal_not_acted_on`` and the correction the function gave
(``functions_agent_refusal_round``, from 1.0.102). Every agent invocation run here has it, with
or without a journal: the chat agent, an orchestration step's agent and a delegated agent.

A reply that goes back to its agent is kept. If the agent's next end has no text, the kept
reply is the turn's reply (``ReturnedReply``, from 1.0.160): in run 21 (AGT-02) a held reply
was dropped when the agent ended again without writing, and the person was told the agent had
written nothing.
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
from agent_execution_context import called_function, current_agent_execution, current_workflow_identity
from functions_action_manifest import get_action_origin
from functions_agent_refusal_round import ARGUMENT_REFUSAL_NOT_ACTED_ON_CODE, refusal_round
from functions_agent_source_search import with_source_search
from functions_operation_journal_context import current_step_calls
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


def reply_text(result):
    """The text one reply item carries: a message, a streamed chunk or a string; ``""`` for none."""
    content = getattr(result, "content", result)
    return str(content) if content else ""


def _is_reply(message):
    """Whether a thread message is text the model wrote: not a call, a result or the application's."""
    return (
        message.role == AuthorRole.ASSISTANT
        and not any(isinstance(item, (FunctionCallContent, FunctionResultContent)) for item in message.items)
        and bool(reply_text(message).strip())
    )


def _thread_returned_reply(history):
    """The reply a restored thread holds as returned to its agent and not yet replaced, or ``None``.

    The reply written just before the thread's last finding message, when no reply follows that
    finding: the turn stopped for a person in the round the finding gave the agent. The finding's
    message is found by its marker, never by its text.
    """
    messages = history.messages
    marked = [
        index for index, message in enumerate(messages)
        if isinstance(message.metadata, dict) and message.metadata.get(FINDING_MARKER)
    ]
    if not marked or marked[-1] == 0 or any(_is_reply(message) for message in messages[marked[-1] + 1:]):
        return None
    earlier = messages[marked[-1] - 1]
    return earlier if _is_reply(earlier) else None


class ReturnedReply:
    """The reply that went back to its agent with a finding, kept until the agent ends again.

    A reply returned to the agent is not shown to the person: the agent continues its thread from
    it and the finding, and its next reply is the turn's. If that next end has no text, the
    returned reply is the only reply the agent wrote, and it is delivered (from 1.0.160). The
    refused-call round records that it was (``rounds.note_earlier_reply_delivered``). A turn
    continued after a form starts from the returned reply its thread holds, so the rule is the
    same on both sides of the form.
    """

    def __init__(self, kept=None):
        self.items = [kept] if kept is not None else []

    def keep(self, items):
        """Keep the items of the reply that is going back to the agent, when it has text."""
        items = list(items)
        self.items = items if any(reply_text(item).strip() for item in items) else []

    def due(self, wrote):
        """Whether the kept reply is delivered: the agent's end after it wrote no text."""
        return bool(self.items) and not wrote

    def text(self):
        return "".join(reply_text(item) for item in self.items)


def _refusal_finding(journal, rounds):
    """The correction given in place of a reply that followed a refused call, or ``None``.

    Given once per agent turn, as a thread message the agent continues from. Never while the
    turn waits on a person or has failed.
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
        # The call's record keeps the name the agent called it under (from 1.0.261).
        with called_function(*_call_name(context.function)):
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


def returned_values(history, call_ids):
    """``[(function name, result)]`` a saved thread holds for these calls, in their order (from 1.0.269)."""
    results = {
        item.id: item for message in history.messages for item in message.items
        if isinstance(item, FunctionResultContent)
    }
    return [(results[call_id].function_name, results[call_id].result) for call_id in call_ids if call_id in results]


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
        # The findings given in place of the agent's reply in this invocation, read back from
        # the thread's messages on a continuation (FINDING_MARKER), with the reply a restored
        # thread holds as returned and not yet replaced.
        self.findings = []
        self.returned = None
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
        calls = current_step_calls()
        try:
            checkpoint = state.read(self.user_id, self.checkpoint_id, record_type="credential_checkpoint")
        except LookupError:
            checkpoint = None
        except ActionCredentialError as error:
            # A form nobody answered in time outlives the thread it stopped. The step then starts
            # again, and is told what was not given (from 1.0.269).
            if error.code != "credential_request_expired" or calls is None or not calls.resumes_form:
                raise
            checkpoint = None
        if checkpoint is not None and checkpoint["conversation_id"] != self.conversation_id:
            raise ActionCredentialError("credential_checkpoint_changed")
        entry = checkpoint["value"].get(self.key) if checkpoint is not None else None
        if calls is not None:
            # What the step did before it stopped; without it the step may have made a change.
            calls.restore((entry or {}).get("step_calls"))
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
        self.returned = _thread_returned_reply(history)
        return history

    def save(self, history, *, completed=False, response=None):
        self.collect_sources()
        calls = current_step_calls()
        for _attempt in range(5):
            try:
                checkpoint = state.read(self.user_id, self.checkpoint_id, record_type="credential_checkpoint")
            except LookupError:
                checkpoint = None
            entries = dict(checkpoint["value"]) if checkpoint else {}
            entries[self.key] = {
                "signature": self.signature, "history": history.serialize(), "completed": completed,
                "response": response, "sources": deepcopy(self.sources),
                **({"step_calls": calls.saved_state()} if calls is not None else {}),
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
            # A value the person gave at a call is put into a copy of it by the step's kernel, so
            # the thread keeps the call as its model wrote it (functions_orchestration_step_kernel).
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
    if descriptor.get("user_input_enabled") and interactive:
        # Only invocation-owned interactive kernels reach this path.
        from semantic_kernel_plugins.user_input_plugin import (
            UserInputPlugin, INTERACTIVE_INPUT_INSTRUCTIONS, USER_INPUT_PLUGIN_NAME, log_question_function_offered,
        )

        function_present = USER_INPUT_PLUGIN_NAME in agent.kernel.plugins
        if not function_present:
            agent.kernel.add_plugin(UserInputPlugin(), plugin_name=USER_INPUT_PLUGIN_NAME)
        # The agent's other interaction: a typed decline for a request outside its scope.
        scope_plugin_name, scope_plugin = continuation_services().create_scope_plugin()
        if scope_plugin_name not in agent.kernel.plugins:
            agent.kernel.add_plugin(scope_plugin, plugin_name=scope_plugin_name)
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
    return CredentialJournal(
        agent.kernel, key, _signature(agent), frame.identity.user_id, frame.identity.conversation_id,
    )


async def _prepare_agent(journal, agent, messages, kwargs):
    history = journal.load()
    if history:
        await journal.resume_calls(
            history, arguments=agent.arguments, function_behavior=agent.function_choice_behavior,
        )
        thread = ChatHistoryAgentThread(history)
        return thread, {"messages": None, "thread": thread, **kwargs}
    thread = kwargs.pop("thread", None) or ChatHistoryAgentThread()
    # A new thread for a chat turn opens with the agent's own document search for the request.
    return thread, {"messages": await with_source_search(agent, messages), "thread": thread, **kwargs}


def _stands(earlier, result, rounds):
    """The result of a round given after a reply went back to its agent.

    The agent's next reply, unless that end has no text: then the earlier reply is the only one
    it wrote, and it stands.
    """
    if reply_text(earlier).strip() and not reply_text(result).strip():
        rounds.note_earlier_reply_delivered()
        return earlier
    return result


async def invoke_credential_agent(agent, messages, **kwargs):
    journal = _journal_for(agent, messages)
    with refusal_round(agent) as rounds:
        if journal is None:
            result = await _invoke_round(
                agent, rounds, messages=await with_source_search(agent, messages), **kwargs,
            )
            thread = getattr(result, "thread", None)
            finding = _refusal_finding(None, rounds) if thread is not None else None
            if finding is not None:
                # The reply followed a refused call: the agent continues from its reply and the
                # correction, and its next reply is the result.
                again = await _invoke_round(agent, rounds, **{**kwargs, "messages": [finding], "thread": thread})
                result = _stands(result, again, rounds)
            return result
        with journal.scope():
            loaded = journal.load()
            if loaded is not None and journal.loaded.get("completed"):
                return ChatMessageContent(role="assistant", content=journal.loaded["response"] or "")
            thread, kwargs = await _prepare_agent(journal, agent, messages, kwargs)
            rounds.restore(journal.findings)
            result = await _invoke_round(agent, rounds, **kwargs)
            finding = _refusal_finding(journal, rounds)
            if finding is not None:
                again = await _invoke_round(agent, rounds, **{**kwargs, "messages": [finding]})
                # A round that stopped for a person or failed has no reply to compare.
                result = again if journal.pending is not None or journal.failure is not None else _stands(
                    result, again, rounds,
                )
            elif journal.returned is not None and journal.pending is None and journal.failure is None:
                # A turn continued after a form: the reply its thread holds as returned stands
                # when this end has no text.
                result = _stands(journal.returned, result, rounds)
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
        returned = ReturnedReply()
        if journal is None:
            round_kwargs = {"messages": await with_source_search(agent, messages), **kwargs}
            while round_kwargs is not None:
                held, thread, wrote = [], None, False
                async with aclosing(agent.invoke_stream(**round_kwargs)) as stream:
                    async for result in stream:
                        thread = getattr(result, "thread", None) or thread
                        rounds.note_reply(result)
                        wrote = wrote or bool(reply_text(result).strip())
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
                    if returned.due(wrote):
                        # The agent ended again without writing: the reply that went back to it
                        # is the only one it wrote, and it is delivered (from 1.0.160).
                        rounds.note_earlier_reply_delivered()
                        for item in returned.items:
                            yield item
                    while held:
                        yield held.pop(0)
                    round_kwargs = None
                else:
                    returned.keep(held)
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
            # A turn continued after a form starts from the returned reply its thread holds.
            returned = ReturnedReply(journal.returned)
            round_kwargs = kwargs
            earlier_delivered = False
            while round_kwargs is not None:
                held, wrote = [], False
                async with aclosing(agent.invoke_stream(**round_kwargs)) as stream:
                    async for result in stream:
                        if journal.pending is not None or journal.failure is not None:
                            continue
                        rounds.note_reply(result)
                        wrote = wrote or bool(reply_text(result).strip())
                        if rounds.due():
                            # Held while the reply follows a refused call (from 1.0.102): if the
                            # reply ends the stream, it goes back to the agent with the correction.
                            held.append(result)
                            continue
                        while held:
                            yield held.pop(0)
                        yield result
                finding = _refusal_finding(journal, rounds)
                if finding is None:
                    # Never while the turn waits on a person or has failed: the kept reply stays
                    # in the thread, and the turn's reply is written after the person answers.
                    if returned.due(wrote) and journal.pending is None and journal.failure is None:
                        rounds.note_earlier_reply_delivered()
                        earlier_delivered = True
                        for item in returned.items:
                            yield item
                    while held:
                        yield held.pop(0)
                    round_kwargs = None
                else:
                    returned.keep(held)
                    held.clear()
                    round_kwargs = {**kwargs, "messages": [finding]}
            if journal.failure:
                raise journal.failure
            journal.collect_sources()
            history = ChatHistory(messages=[message async for message in thread.get_messages()])
            if journal.pending or journal.loaded:
                # The reply a completed continuation gives again: the one that was delivered.
                response = None
                if journal.pending is None:
                    response = returned.text() if earlier_delivered else (
                        history.messages[-1].content if history.messages else None
                    )
                journal.save(history, completed=journal.pending is None, response=response)
            if journal.pending:
                raise journal.pending
